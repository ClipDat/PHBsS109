"""
traction_scan.py - finds days-old coins with real traction (GeckoTerminal, free)
and paper-trades each alert. Runs on GitHub Actions every ~20 min.
State: traction_state.json   Results: traction_trades.csv
Not financial advice. Most coins lose money.
"""

import csv
import json
import os
import time
from datetime import datetime, timezone

import requests

BASE_TOPIC = os.environ.get("NTFY_TOPIC", "changeme-topic").strip()
NTFY_TOPIC = f"{BASE_TOPIC}-traction"      # traction coins have their own ntfy topic
STATE_FILE = "traction_state.json"
TRADES_FILE = "traction_trades.csv"
NETWORKS = ["solana", "base", "eth", "bsc"]
BASE = "https://api.geckoterminal.com/api/v2"

# ---------------- strategies (paper money only) ----------------
# Two separate experiments, each with its own counter. Based on the Dec 12-20 research coins:
#  steady   : older coins without one-sided buying rugged far less (33% vs 70%). Get in, get out fast.
#  eth_pump : ETH coins often double before they die. Take 2x and leave. Most of these go to ZERO.
VERSION = "v2"               # change this to start the counters at 0 again
MIN_VOL24_USD = 30_000
MIN_TX24 = 100
MIN_BUYERS24 = 30
MIN_LIQ_USD = 30_000
MAX_FDV_USD = 100_000_000
STRATEGIES = {
    "steady":   dict(networks=("solana", "base", "bsc"), min_age=18, max_age=336, max_buy_sell=1.5,
                     take_profit=1.00, stop_loss=0.30, max_hold_h=6, max_open=15),
    "eth_pump": dict(networks=("eth",), min_age=6, max_age=336, max_buy_sell=None,
                     take_profit=1.00, stop_loss=None, max_hold_h=24, max_open=15),
}
MAX_ALERTS_PER_RUN = 5

# ---------------- paper trading ----------------
BET_USD = 250                # small, because these pools are small
SIM_FEE = 0.01               # per side (DEX + platform fee), check real fees
SIM_TX_USD = 1.0             # network/priority fee per transaction (can be higher on ETH)
EMPTY_POOL = 0.2             # liquidity below 20% of entry = being drained, its price is not real
EMPTY_CHECKS = 3             # must stay that low this many checks before it counts as a rug

HEADERS = {"Accept": "application/json;version=20230302"}


# ---------------- helpers ----------------
def num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def age_hours(created):
    try:
        dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    except Exception:
        return None


def get(url, params=None):
    for attempt in range(2):
        r = requests.get(url, headers=HEADERS, params=params, timeout=25)
        if r.status_code == 429 and attempt == 0:
            time.sleep(25)
            continue
        r.raise_for_status()
        return r.json()


def pace():
    time.sleep(2.2)   # free limit is 30 calls/min


def parse_pool(p, network):
    a = p.get("attributes") or {}
    tx = a.get("transactions") or {}
    t6, t24 = tx.get("h6") or {}, tx.get("h24") or {}
    vol = a.get("volume_usd") or {}
    chg = a.get("price_change_percentage") or {}
    return {
        "network": network,
        "addr": a.get("address"),
        "name": a.get("name") or "?",
        "price": num(a.get("base_token_price_usd")),
        "liq": num(a.get("reserve_in_usd")),
        "fdv": num(a.get("fdv_usd")),
        "age_h": age_hours(a.get("pool_created_at")),
        "vol24": num(vol.get("h24")),
        "c1": num(chg.get("h1")), "c6": num(chg.get("h6")), "c24": num(chg.get("h24")),
        "tx24": num(t24.get("buys")) + num(t24.get("sells")),
        "buyers24": num(t24.get("buyers")),
        "buys6": num(t6.get("buys")), "sells6": num(t6.get("sells")),
    }


def reject_reason(c):
    """Checks every strategy shares."""
    if not c["addr"] or c["price"] <= 0:
        return "no_data"
    if c["age_h"] is None:
        return "age"
    if c["liq"] < MIN_LIQ_USD:
        return "liquidity"
    if not 0 < c["fdv"] <= MAX_FDV_USD:
        return "fdv"
    if c["vol24"] < MIN_VOL24_USD:
        return "volume"
    if c["tx24"] < MIN_TX24 or c["buyers24"] < MIN_BUYERS24:
        return "activity"
    return None


def pick_strategy(c):
    """(strategy name, None) or (None, reason)."""
    reason = reject_reason(c)
    if reason:
        return None, reason
    for name, s in STRATEGIES.items():
        if c["network"] not in s["networks"]:
            continue
        if not s["min_age"] <= c["age_h"] <= s["max_age"]:
            return None, "age"
        if s["max_buy_sell"] and c["buys6"] / max(c["sells6"], 1) >= s["max_buy_sell"]:
            return None, "one_sided_buying"
        return name, None
    return None, "network"


# ---------------- state ----------------
def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except Exception:
        s = {}
    s.setdefault("seen", {})
    s.setdefault("open", {})
    if s.get("version") != VERSION:      # new strategy: counters to 0, old trades stay in the CSV as "v1"
        s["old_totals"], s["old_open"] = s.get("totals"), s.get("open")
        s["open"], s["totals"], s["version"] = {}, {}, VERSION
        s["seen"] = {}
    for name in STRATEGIES:
        s["totals"].setdefault(name, {"n": 0, "wins": 0, "pnl": 0.0})
    return s


def save_state(s):
    cutoff = time.time() - 14 * 86400
    s["seen"] = {k: v for k, v in s["seen"].items() if v > cutoff}
    with open(STATE_FILE, "w") as f:
        json.dump(s, f)


CSV_COLS = ["entry_time", "exit_time", "network", "name", "pool", "entry_price", "exit_price", "reason",
            "hold_h", "peak_multiple", "pnl_usd", "pnl_pct", "strategy"]


def ensure_csv():
    rows = []
    if os.path.exists(TRADES_FILE):
        with open(TRADES_FILE, newline="") as f:
            rows = list(csv.reader(f))
        if rows and rows[0] == CSV_COLS:
            return
        rows = [r + ["v1"] for r in rows[1:]]        # one time: label the old trades
    with open(TRADES_FILE, "w", newline="") as f:
        csv.writer(f).writerows([CSV_COLS] + rows)


# ---------------- paper trading ----------------
def open_position(c, strategy, now):
    side = c["liq"] / 2                              # half of the pool is the money side
    entry_eff = c["price"] * (1 + BET_USD / side)    # our own buy pushes the price up
    return {
        "strategy": strategy, "liq0": c["liq"], "low": 0,
        "addr": c["addr"], "network": c["network"], "name": c["name"],
        "entry_t": now, "entry_price": c["price"],
        "tokens": BET_USD * (1 - SIM_FEE) / entry_eff,
        "invested": BET_USD + SIM_TX_USD,
        "peak_ratio": 1.0, "last_ratio": 1.0, "last_price": c["price"], "miss": 0,
    }


def position_ratio(pos, price, liq):
    side, worth = max(liq, 0) / 2, pos["tokens"] * price
    got = worth * side / (worth + side) if worth > 0 and side > 0 else 0.0   # can never get more than the pool holds
    return max(0.0, got * (1 - SIM_FEE) - SIM_TX_USD) / pos["invested"]


def exit_reason(pos, ratio, now):
    pos["peak_ratio"] = max(pos["peak_ratio"], ratio)
    s = STRATEGIES[pos["strategy"]]
    if ratio >= 1 + s["take_profit"]:
        return "take_profit"
    if s["stop_loss"] is not None and ratio <= 1 - s["stop_loss"]:
        return "stop_loss"
    if now - pos["entry_t"] >= s["max_hold_h"] * 3600:
        return "timeout"
    return None


def close_position(state, pos, reason, ratio, price, now):
    pnl = ratio * pos["invested"] - pos["invested"]
    t = state["totals"][pos["strategy"]]
    t["n"] += 1
    t["wins"] += 1 if pnl > 0 else 0
    t["pnl"] += pnl
    ensure_csv()
    with open(TRADES_FILE, "a", newline="") as f:
        csv.writer(f).writerow([
            time.strftime("%Y-%m-%d %H:%M", time.gmtime(pos["entry_t"])),
            time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)),
            pos["network"], pos["name"], pos["addr"], pos["entry_price"], price, reason,
            round((now - pos["entry_t"]) / 3600, 1), round(pos["peak_ratio"], 2),
            round(pnl, 2), round(pnl / pos["invested"] * 100, 1), pos["strategy"]])
    state["open"].pop(pos["addr"], None)
    print(f"SIM closed {pos['name']} ({reason}): {pnl:+.0f} USD")


def refresh_open(state, now):
    by_net = {}
    for pos in state["open"].values():
        by_net.setdefault(pos["network"], []).append(pos["addr"])
    for net, addrs in by_net.items():
        found = {}
        for i in range(0, len(addrs), 30):
            chunk = addrs[i:i + 30]
            try:
                data = get(f"{BASE}/networks/{net}/pools/multi/{','.join(chunk)}")
                pace()
            except Exception as e:
                print(f"Refresh failed {net}: {e}")
                continue
            for p in data.get("data", []):
                c = parse_pool(p, net)
                if c["addr"]:
                    found[c["addr"]] = c
        for addr in addrs:
            pos = state["open"].get(addr)
            if not pos:
                continue
            c = found.get(addr)
            if not c or c["price"] <= 0:
                pos["miss"] += 1
                if pos["miss"] >= 4:                 # vanished from the site: assume the money is gone
                    close_position(state, pos, "no_data", 0.0, 0.0, now)
                continue
            pos["miss"] = 0
            if c["liq"] < EMPTY_POOL * pos["liq0"]:
                pos["low"] += 1                      # wait: a single low reading can be a glitch
                if pos["low"] >= EMPTY_CHECKS:
                    close_position(state, pos, "rug", position_ratio(pos, c["price"], c["liq"]), c["price"], now)
                continue
            pos["low"] = 0
            ratio = position_ratio(pos, c["price"], c["liq"])
            pos["last_ratio"], pos["last_price"] = ratio, c["price"]
            reason = exit_reason(pos, ratio, now)
            if reason:
                close_position(state, pos, reason, ratio, c["price"], now)


# ---------------- alerts ----------------
def send(title, message):
    try:
        requests.post(f"https://ntfy.sh/{NTFY_TOPIC}", data=message.encode("utf-8"),
                      headers={"Title": title.encode("utf-8"), "Priority": "default",
                               "Tags": "chart_with_upwards_trend"}, timeout=10)
    except requests.RequestException as e:
        print(f"ntfy failed: {e}")


def announce_topic(state):
    """Once: tell the old topic where these alerts went, and put a first message in the new one."""
    if state.get("topic_announced"):
        return
    try:
        for topic, text in ((BASE_TOPIC, f"Traction coin alerts moved. In the ntfy app, subscribe to:\n{NTFY_TOPIC}"),
                            (NTFY_TOPIC, "Traction coin alerts will arrive here.")):
            requests.post(f"https://ntfy.sh/{topic}", data=text.encode("utf-8"),
                          headers={"Title": "Traction coins: new topic"}, timeout=10).raise_for_status()
        state["topic_announced"] = True
    except requests.RequestException as e:
        print(f"topic announcement failed, will retry next run: {type(e).__name__}")


def main():
    state = load_state()
    announce_topic(state)
    ensure_csv()
    now = time.time()
    refresh_open(state, now)

    cands, rejects = {}, {}
    for net in NETWORKS:
        for path, params in ((f"networks/{net}/trending_pools", None),
                             (f"networks/{net}/pools", {"order": "h24_volume_usd_desc", "page": 1}),
                             (f"networks/{net}/pools", {"order": "h24_volume_usd_desc", "page": 2}),
                             (f"networks/{net}/pools", {"order": "h24_tx_count_desc", "page": 1})):
            try:
                data = get(f"{BASE}/{path}", params)
            except Exception as e:
                print(f"Fetch failed {net}/{path}: {e}")
                continue
            pace()
            for p in data.get("data", []):
                c = parse_pool(p, net)
                if not c["addr"] or c["addr"] in state["seen"] or c["addr"] in state["open"]:
                    continue
                c["strategy"], reason = pick_strategy(c)
                if reason:
                    rejects[reason] = rejects.get(reason, 0) + 1
                else:
                    cands[c["addr"]] = c

    top = sorted(cands.values(), key=lambda c: c["vol24"], reverse=True)[:MAX_ALERTS_PER_RUN]
    lines = []
    for i, c in enumerate(top, 1):
        state["seen"][c["addr"]] = now
        strat = c["strategy"]
        opened = sum(p["strategy"] == strat for p in state["open"].values()) < STRATEGIES[strat]["max_open"]
        if opened:
            state["open"][c["addr"]] = open_position(c, strat, now)
        lines.append(
            f"{i}. [{strat}] {c['name']} ({c['network'].upper()}) | age {c['age_h']:.0f}h\n"
            f"Liq ${c['liq']:,.0f} | FDV ${c['fdv']:,.0f} | vol24 ${c['vol24']:,.0f}\n"
            f"Change 1h {c['c1']:+.0f}% | 6h {c['c6']:+.0f}% | 24h {c['c24']:+.0f}% | "
            f"{int(c['buyers24'])} buyers\n"
            f"https://www.geckoterminal.com/{c['network']}/pools/{c['addr']}"
            f"{'' if opened else '  (sim full - not tracked)'}")

    summary = "\n".join(
        f"Paper {name}: {t['n']} closed | win rate {t['wins'] / t['n'] * 100 if t['n'] else 0:.0f}% | "
        f"P&L ${t['pnl']:+,.0f} | {sum(p['strategy'] == name for p in state['open'].values())} open"
        for name, t in state["totals"].items())
    print(summary)
    print("Rejected:", rejects, "| passed:", len(cands))

    if lines:
        send(f"📈 Traction coins ({len(lines)})",
             "\n\n".join(lines) + f"\n\n{summary}\n"
             "Check holders/contract (e.g. RugCheck) before buying. Not advice.")
    save_state(state)


if __name__ == "__main__":
    main()
