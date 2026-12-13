"""
traction_research.py - DATA COLLECTION ONLY (no alerts, no trades).

Logs lots of days/weeks-old coins with LOOSE filters, follows each one for
7 days, and writes one row per finished coin to traction_research.csv with
its features at discovery and what happened afterwards. Use
analyze_traction.py to see which features go with coins that took off.

Two sources, so the data is not only "coins that already pumped":
  src=hot  : trending / top-volume pools (biased toward winners)
  src=new  : newest pools with some liquidity, followed until they are days
             old (unbiased cohort, shows how many die)
State: research_state.json   Results: traction_research.csv
"""

import csv
import json
import os
import time

import traction_scan as ts

STATE_FILE = "research_state.json"
OUT_FILE = "traction_research.csv"
NETWORKS = ["solana", "base", "eth", "bsc"]

# loose discovery filters
MIN_AGE_H = 6
MAX_AGE_H = 336            # 14 days
MIN_LIQ = 20_000
MAX_FDV = 100_000_000
MIN_VOL24 = 30_000
MIN_TX24 = 100
MIN_BUYERS24 = 30
NEW_MIN_LIQ = 15_000       # 'new' cohort: fresh pools, age < MIN_AGE_H allowed
NEW_MAX_PER_NET = 5        # newest pools kept per network per run
MAX_NEW_TRACKED = 100      # so fresh pools can't crowd out the 'hot' cohort

FOLLOW_H = 168             # follow each coin for 7 days
MAX_TRACKED = 300
CHECKPOINTS = [1, 3, 6, 12, 24, 48, 72, 120, 168]
RUG_LIQ_RATIO = 0.2        # liquidity below 20% of start = rug / dead
TAKEOFF = 2.0              # 'took off' = peak price >= 2x discovery price

FEATURES = ["network", "src", "age_h", "liq", "fdv", "vol24", "tx24", "buyers24",
            "buys6", "sells6", "c1", "c6", "c24"]
COLS = (["found_at", "addr", "name"] + FEATURES +
        ["price0", "peak_mult", "final_mult", "min_liq_ratio", "final_liq_ratio",
         "mult_6h", "mult_24h", "mult_72h", "hours_followed", "ended_by",
         "rug", "took_off", "held_gain"])


def passes_hot(c):
    return (c["addr"] and c["price"] > 0 and c["age_h"] is not None
            and MIN_AGE_H <= c["age_h"] <= MAX_AGE_H and c["liq"] >= MIN_LIQ
            and 0 < c["fdv"] <= MAX_FDV and c["vol24"] >= MIN_VOL24
            and c["tx24"] >= MIN_TX24 and c["buyers24"] >= MIN_BUYERS24)


def passes_new(c):
    return (c["addr"] and c["price"] > 0 and c["age_h"] is not None
            and c["age_h"] <= MAX_AGE_H and c["liq"] >= NEW_MIN_LIQ)


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except Exception:
        s = {}
    s.setdefault("tracked", {})
    s.setdefault("seen", {})
    return s


def save_state(s):
    cutoff = time.time() - 30 * 86400
    s["seen"] = {k: v for k, v in s["seen"].items() if v > cutoff}
    with open(STATE_FILE, "w") as f:
        json.dump(s, f)


def ensure_csv():
    if not os.path.exists(OUT_FILE):
        with open(OUT_FILE, "w", newline="") as f:
            csv.writer(f).writerow(COLS)


def start_tracking(state, c, src, now):
    feats = {k: c.get(k) for k in FEATURES if k in c}
    feats["src"] = src
    feats["c1"], feats["c6"], feats["c24"] = c["c1"], c["c6"], c["c24"]
    state["tracked"][c["addr"]] = {
        "addr": c["addr"], "name": c["name"], "t0": now, "feats": feats,
        "price0": c["price"], "liq0": max(c["liq"], 1.0),
        "peak": c["price"], "min_liq": c["liq"], "last_price": c["price"],
        "last_liq": c["liq"], "snaps": {}, "miss": 0,
    }
    state["seen"][c["addr"]] = now


def finish(state, pos, reason, now):
    p0 = pos["price0"]
    hours = (now - pos["t0"]) / 3600
    final_mult = pos["last_price"] / p0
    liq_ratio = pos["last_liq"] / pos["liq0"]
    min_ratio = pos["min_liq"] / pos["liq0"]
    rug = int(min_ratio < RUG_LIQ_RATIO or final_mult < 0.1)
    peak_mult = pos["peak"] / p0
    row = {"found_at": time.strftime("%Y-%m-%d %H:%M", time.gmtime(pos["t0"])),
           "addr": pos["addr"], "name": pos["name"]}
    for k in FEATURES:
        v = pos["feats"].get(k)
        row[k] = round(v, 4) if isinstance(v, float) else v
    row.update({
        "price0": p0, "peak_mult": round(peak_mult, 3),
        "final_mult": round(final_mult, 3),
        "min_liq_ratio": round(min_ratio, 3), "final_liq_ratio": round(liq_ratio, 3),
        "mult_6h": pos["snaps"].get("6", ""), "mult_24h": pos["snaps"].get("24", ""),
        "mult_72h": pos["snaps"].get("72", ""),
        "hours_followed": round(hours, 1), "ended_by": reason, "rug": rug,
        "took_off": int(peak_mult >= TAKEOFF and not rug),
        "held_gain": int(final_mult >= 1.0 and not rug)})
    ensure_csv()
    with open(OUT_FILE, "a", newline="") as f:
        csv.DictWriter(f, fieldnames=COLS).writerow(row)
    state["tracked"].pop(pos["addr"], None)


def refresh(state, now):
    by_net = {}
    for pos in state["tracked"].values():
        by_net.setdefault(pos["feats"]["network"], []).append(pos["addr"])
    for net, addrs in by_net.items():
        found = {}
        for i in range(0, len(addrs), 30):
            try:
                data = ts.get(f"{ts.BASE}/networks/{net}/pools/multi/{','.join(addrs[i:i + 30])}")
                ts.pace()
            except Exception as e:
                print(f"refresh failed {net}: {e}")
                continue
            for p in data.get("data", []):
                c = ts.parse_pool(p, net)
                if c["addr"]:
                    found[c["addr"]] = c
        for addr in addrs:
            pos = state["tracked"].get(addr)
            if not pos:
                continue
            c = found.get(addr)
            age = (now - pos["t0"]) / 3600
            if not c or c["price"] <= 0:
                pos["miss"] += 1
                if pos["miss"] >= 4:
                    finish(state, pos, "no_data", now)
                continue
            pos["miss"] = 0
            pos["last_price"] = c["price"]
            pos["peak"] = max(pos["peak"], c["price"])
            if c["liq"] > 0:      # the API sometimes returns 0 for fresh pools: ignore, not a rug
                pos["last_liq"] = c["liq"]
                pos["min_liq"] = min(pos["min_liq"], c["liq"])
            for cp in CHECKPOINTS:       # first run after a checkpoint records it
                if age >= cp and str(cp) not in pos["snaps"]:
                    pos["snaps"][str(cp)] = round(c["price"] / pos["price0"], 3)
            if pos["min_liq"] / pos["liq0"] < RUG_LIQ_RATIO:
                finish(state, pos, "rug", now)
            elif age >= FOLLOW_H:
                finish(state, pos, "done", now)


def discover(state, now):
    added = {"hot": 0, "new": 0}
    feeds = []
    for net in NETWORKS:
        feeds += [(net, "hot", f"networks/{net}/trending_pools", None),
                  (net, "hot", f"networks/{net}/pools", {"order": "h24_volume_usd_desc", "page": 1}),
                  (net, "hot", f"networks/{net}/pools", {"order": "h24_volume_usd_desc", "page": 2}),
                  (net, "hot", f"networks/{net}/pools", {"order": "h24_tx_count_desc", "page": 1}),
                  (net, "new", f"networks/{net}/new_pools", None)]
    for net, src, path, params in feeds:
        try:
            data = ts.get(f"{ts.BASE}/{path}", params)
        except Exception as e:
            print(f"fetch failed {path}: {e}")
            continue
        ts.pace()
        pools = [ts.parse_pool(p, net) for p in data.get("data", [])]
        if src == "new":
            pools = sorted(pools, key=lambda c: c["liq"], reverse=True)[:NEW_MAX_PER_NET]
        for c in pools:
            if not c["addr"] or c["addr"] in state["seen"] or c["addr"] in state["tracked"]:
                continue
            if len(state["tracked"]) >= MAX_TRACKED:
                return added
            if src == "new" and sum(1 for p in state["tracked"].values()
                                    if p["feats"]["src"] == "new") >= MAX_NEW_TRACKED:
                continue
            if (passes_hot(c) if src == "hot" else passes_new(c)):
                start_tracking(state, c, src, now)
                added[src] += 1
    return added


def main():
    state = load_state()
    ensure_csv()
    now = time.time()
    refresh(state, now)
    added = discover(state, now)
    print(f"research: tracking {len(state['tracked'])} | added hot={added['hot']} new={added['new']}")
    save_state(state)


if __name__ == "__main__":
    main()
