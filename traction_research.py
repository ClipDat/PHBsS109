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

import calendar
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
SECOND_LOOK_H = 18         # a hot coin first seen younger than this is logged again (src=hot18) once it is this old
MAX_NEW_TRACKED = 100      # so fresh pools can't crowd out the 'hot' cohort

FOLLOW_H = 168             # follow each coin for 7 days
MAX_TRACKED = 300
CHECKPOINTS = [1, 3, 6, 12, 24, 48, 72, 120, 168]
RUG_LIQ_RATIO = 0.2        # liquidity below 20% of start = suspicious
RUG_CHECKS = 3             # ...and only a rug if it stays that low for this many checks
RUG_CONFIRM_H = 2          # ...spread over at least this many hours
RECHECK_SECONDS = 180      # stop the clean-up after this long; the rest waits for the next run
LOOKUPS_PER_RUN = 10       # 'did it move to another pool?' questions per run
RECHECK_PER_RUN = 20       # old "rug" rows re-verified per run (one-time clean-up)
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


def start_tracking(state, c, src, now, key=None):
    key = key or c["addr"]
    feats = {k: c.get(k) for k in FEATURES if k in c}
    feats["src"] = src
    feats["c1"], feats["c6"], feats["c24"] = c["c1"], c["c6"], c["c24"]
    state["tracked"][key] = {
        "key": key, "pool": c["addr"], "addr": c["addr"], "name": c["name"], "t0": now, "feats": feats,
        "price0": c["price"], "liq0": max(c["liq"], 1.0),
        "peak": c["price"], "min_liq": c["liq"], "last_price": c["price"],
        "last_liq": c["liq"], "snaps": {}, "miss": 0,
    }
    state["seen"][key] = now
    if src == "hot" and c["age_h"] < SECOND_LOOK_H:
        state["seen"][c["addr"] + "@young"] = now    # due for a second look later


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
    state["tracked"].pop(pos.get("key", pos["addr"]), None)


def token_of(p):
    """Token address of a pool from the API answer ('solana_ABC' -> 'ABC')."""
    try:
        return p["relationships"]["base_token"]["data"]["id"].split("_", 1)[1]
    except (KeyError, TypeError, IndexError):
        return None


def fetch_pools(net, addrs):
    """{pool address: (parsed pool, token address)}; None marks a failed request, so it is not taken as a dead coin."""
    found = {}
    for i in range(0, len(addrs), 30):
        chunk = addrs[i:i + 30]
        try:
            data = ts.get(f"{ts.BASE}/networks/{net}/pools/multi/{','.join(chunk)}")
        except Exception as e:
            print(f"refresh failed {net}: {type(e).__name__}")
            found.update({a: None for a in chunk})
            continue
        finally:
            ts.pace()
        for p in data.get("data", []):
            c = ts.parse_pool(p, net)
            if c["addr"]:
                found[c["addr"]] = (c, token_of(p))
    return found


def healthy_pool(net, token, need_liq):
    """The coin's most traded pool that still has enough liquidity: (address, price, liquidity) or None.
    Finds coins that only moved to another pool. Raises if the API does not answer."""
    data = ts.get(f"{ts.BASE}/networks/{net}/tokens/{token}/pools")
    ts.pace()
    best = None
    for p in data.get("data", []):
        c = ts.parse_pool(p, net)
        if token_of(p) == token and c["addr"] and c["price"] > 0 and c["liq"] >= need_liq and c["vol24"] > 0:
            if best is None or c["vol24"] > best[0]:
                best = (c["vol24"], c["addr"], c["price"], c["liq"])
    return best[1:] if best else None


def take_reading(pos, price, liq, now):
    """Store one trustworthy reading (the pool still has liquidity)."""
    pos.pop("low", None)
    pos["last_price"], pos["last_liq"] = price, liq
    pos["peak"] = max(pos["peak"], price)
    pos["min_liq"] = min(pos["min_liq"], liq)
    age = (now - pos["t0"]) / 3600
    for cp in CHECKPOINTS:       # first run after a checkpoint records it
        if age >= cp and str(cp) not in pos["snaps"]:
            pos["snaps"][str(cp)] = round(price / pos["price0"], 3)


def refresh(state, now):
    by_net, lookups = {}, 0
    for key, pos in state["tracked"].items():
        by_net.setdefault(pos["feats"]["network"], []).append(key)
    for net, keys in by_net.items():
        found = fetch_pools(net, list(dict.fromkeys(state["tracked"][k].get("pool", k) for k in keys)))
        for key in keys:
            pos = state["tracked"][key]
            pool = pos.get("pool", key)
            got = found.get(pool, ())
            if got is None:                          # request failed: we know nothing, try next run
                continue
            c, token = got if got else (None, None)
            if not c or c["price"] <= 0:
                pos["miss"] += 1
                if pos["miss"] >= 4:
                    finish(state, pos, "no_data", now)
                continue
            pos["miss"] = 0
            if c["liq"] >= RUG_LIQ_RATIO * pos["liq0"]:
                take_reading(pos, c["price"], c["liq"], now)
            else:
                # Nearly empty pool. Its price is meaningless (it can show 40x with nobody able to sell), so it is
                # never stored. Wait for confirmation, then check once whether the coin just moved to another pool.
                low = pos.setdefault("low", {"since": now, "n": 0})
                low["n"] += 1
                if low["n"] < RUG_CHECKS or now - low["since"] < RUG_CONFIRM_H * 3600 or lookups >= LOOKUPS_PER_RUN:
                    continue
                lookups += 1
                try:
                    other = healthy_pool(net, token, RUG_LIQ_RATIO * pos["liq0"]) if token else None
                except Exception as e:
                    print(f"pool lookup failed, will retry: {type(e).__name__}")
                    continue
                if not other:
                    pos["last_price"], pos["last_liq"] = 0.0, c["liq"]         # cannot be sold any more
                    pos["min_liq"] = min(pos["min_liq"], c["liq"])
                    finish(state, pos, "rug", now)
                    continue
                pos["pool"] = other[0]
                take_reading(pos, other[1], other[2], now)
            if (now - pos["t0"]) / 3600 >= FOLLOW_H:
                finish(state, pos, "done", now)


# ---------------- one-time clean-up of rows written by the old rug rule ----------------
def read_rows():
    with open(OUT_FILE, newline="") as f:
        return list(csv.DictReader(f))


def write_rows(rows):
    with open(OUT_FILE, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)


def backfill(net, pool, token, t0):
    """Hourly closing prices of the 7 days after discovery: [(hours since discovery, price)]."""
    data = ts.get(f"{ts.BASE}/networks/{net}/pools/{pool}/ohlcv/hour",
                  {"aggregate": 1, "limit": 1000, "currency": "usd", "token": token})
    ts.pace()
    candles = sorted(((x[0] + 3600 - t0) / 3600, float(x[4])) for x in data["data"]["attributes"]["ohlcv_list"])
    return [(h, p) for h, p in candles if 0 < h <= FOLLOW_H and p > 0]


def recheck_old_rugs(state, now):
    """The old rule called a coin a rug after ONE low reading and stored the fake price of the empty pool."""
    if "recheck" not in state:
        rows, seen = [], set()
        for r in read_rows():
            if r["addr"] not in seen:                # overlapping runs wrote a few coins twice
                seen.add(r["addr"])
                rows.append(r)
        write_rows(rows)
        state["recheck"] = [r["addr"] for r in rows if r["ended_by"] == "rug"]
    todo = state["recheck"][:RECHECK_PER_RUN]
    if not todo:
        return
    rows = {r["addr"]: r for r in read_rows()}
    by_net = {}
    for a in todo:
        if a in rows:
            by_net.setdefault(rows[a]["network"], []).append(a)
    settled, back, started = {a for a in todo if a not in rows}, 0, time.time()
    for net, addrs in by_net.items():
        found = fetch_pools(net, addrs)
        for a in addrs:
            got, r = found.get(a, ()), rows[a]
            if got is None or time.time() - started > RECHECK_SECONDS:
                continue
            liq0, price0 = float(r["liq"]), float(r["price0"])
            t0 = calendar.timegm(time.strptime(r["found_at"], "%Y-%m-%d %H:%M"))
            try:
                other, token = None, None
                if got:
                    c, token = got
                    need = RUG_LIQ_RATIO * liq0
                    other = ((a, c["price"], c["liq"]) if c["liq"] >= need and c["price"] > 0
                             else healthy_pool(net, token, need) if token else None)
                hist = backfill(net, other[0], token, t0) if other else []
            except Exception as e:
                print(f"recheck failed, will retry: {type(e).__name__}")
                continue
            settled.add(a)
            if not hist:                             # really dead: only remove the empty pool's fake price
                if r["peak_mult"] == r["final_mult"]:
                    seen_mults = [float(r[k]) for k in ("mult_6h", "mult_24h", "mult_72h") if r[k]]
                    # the last snapshot could come from the empty pool as well
                    r["peak_mult"] = max([1.0] + [m for m in seen_mults if m != float(r["final_mult"])])
                r["final_mult"], r["rug"], r["took_off"], r["held_gain"] = 0.0, 1, 0, 0
                continue
            back += 1                                # still alive: put it back with its real price history
            del rows[a]
            feats = {k: (float(r[k]) if k not in ("network", "src") and r[k] != "" else r[k]) for k in FEATURES}
            pos = {"addr": a, "name": r["name"], "t0": t0, "feats": feats, "price0": price0, "liq0": max(liq0, 1.0),
                   "peak": max([price0] + [p for _, p in hist]), "min_liq": min(liq0, other[2]),
                   "last_price": hist[-1][1], "last_liq": other[2], "snaps": {}, "miss": 0, "pool": other[0]}
            for cp in CHECKPOINTS:
                later = [p for h, p in hist if h >= cp]
                if later:
                    pos["snaps"][str(cp)] = round(later[0] / price0, 3)
            state["tracked"][a] = pos
    write_rows(list(rows.values()))
    state["recheck"] = [a for a in state["recheck"] if a not in settled]
    for a in [a for a, p in state["tracked"].items() if a in settled and (now - p["t0"]) / 3600 >= FOLLOW_H]:
        finish(state, state["tracked"][a], "done", now)
    print(f"recheck: {len(settled)} old rugs checked, {back} were still alive, {len(state['recheck'])} left")


def discover(state, now):
    added = {"hot": 0, "new": 0, "hot18": 0}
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
            again = f"{c['addr']}@18h"
            if (src == "hot" and f"{c['addr']}@young" in state["seen"] and again not in state["seen"]
                    and passes_hot(c) and c["age_h"] >= SECOND_LOOK_H and len(state["tracked"]) < MAX_TRACKED):
                start_tracking(state, c, "hot18", now, key=again)
                added["hot18"] += 1
                continue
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
    recheck_old_rugs(state, now)
    added = discover(state, now)
    print(f"research: tracking {len(state['tracked'])} | added hot={added['hot']} new={added['new']} second look={added['hot18']}")
    save_state(state)


if __name__ == "__main__":
    main()
