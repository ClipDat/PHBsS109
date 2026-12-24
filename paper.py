"""
Paper trading for the news bot: SIMULATED money only, nothing is ever bought for real.

Rules (change the settings below if you want different ones):
  BUY   when the AI says UP for a stock/coin (not already priced in), $1,000 per position, long only
  SELL  after 24 h, OR when the AI says DOWN about a stock we hold, OR when it falls 4% below the buy price
  Stocks only trade while the US market is open; a signal that arrives at night/weekend waits for the open.
  Crypto trades around the clock.
Every closed trade goes into paper_trades.csv, the whole account into portfolio.json.
The bot also compares itself with simply holding SPY (the US stock market) over the same period.
"""

import csv
import json
import os
from datetime import datetime, timedelta, timezone

STATE_FILE = "portfolio.json"
TRADES_FILE = "paper_trades.csv"

START_CASH = 10_000.0        # pretend account size
POSITION_USD = 1_000.0       # size of each trade
MAX_POSITIONS = 8            # at most this many open at once
HOLD_HOURS = 24              # sell after this long
STOP_LOSS_PCT = 4.0          # sell if the price is this % below what we paid
FEE_PCT = 0.10               # cost per side (fees + slippage), in %
ENTRY_MIN_CONF = "low"       # AI must be at least this sure to open a position (low / medium / high)
EXIT_ON_DOWN_MIN_CONF = "low"  # a DOWN call at least this sure closes a position we hold
PENDING_MAX_HOURS = 20       # a buy signal that cannot be filled (market closed) expires after this long
SUMMARY_HOUR_UTC = 21        # one daily summary push after this hour (US market has closed)

CONF = {"low": 1, "medium": 2, "high": 3}
COLS = ["opened", "closed", "ticker", "entry", "exit", "shares", "pnl_usd", "pnl_pct", "hours_held",
        "reason", "confidence", "why"]


def _now():
    return datetime.now(timezone.utc)


def tradable(ticker):
    """Real stocks/ETFs/coins only: no futures (CL=F) or indexes (^TNX)."""
    return bool(ticker) and "=" not in ticker and not ticker.startswith("^")


def market_open(ticker, q):
    if not q:
        return False
    if ticker.endswith("-USD"):
        return True
    return bool(q.get("fresh"))


def load():
    try:
        with open(STATE_FILE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.setdefault("cash", START_CASH)
    st.setdefault("start_cash", START_CASH)
    st.setdefault("started", _now().isoformat(timespec="seconds"))
    st.setdefault("spy0", None)
    st.setdefault("positions", [])
    st.setdefault("pending", [])
    st.setdefault("last_summary", "")
    return st


def save(st):
    with open(STATE_FILE, "w") as f:
        json.dump(st, f, indent=1)


def tickers_needed():
    st = load()
    return [p["ticker"] for p in st["positions"]] + [p["ticker"] for p in st["pending"]]


def _log_trade(row):
    new = not os.path.exists(TRADES_FILE)
    with open(TRADES_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(COLS)
        w.writerow([row.get(c, "") for c in COLS])


def _money(x):
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def _open(st, ticker, price, conf, why, now):
    cost = POSITION_USD
    fee = cost * FEE_PCT / 100
    pos = dict(ticker=ticker, opened=now.isoformat(timespec="seconds"), entry=price,
               shares=(cost - fee) / price, cost=cost, confidence=conf, why=why)
    st["cash"] -= cost
    st["positions"].append(pos)
    return f"BUY {ticker}: ${cost:,.0f} at {price:,.2f} (AI says up, {conf})\n{why}"


def _close(st, pos, price, reason, now):
    proceeds = pos["shares"] * price * (1 - FEE_PCT / 100)
    pnl = proceeds - pos["cost"]
    pct = pnl / pos["cost"] * 100
    hours = (now - datetime.fromisoformat(pos["opened"])).total_seconds() / 3600
    st["cash"] += proceeds
    st["positions"].remove(pos)
    _log_trade(dict(opened=pos["opened"], closed=now.isoformat(timespec="seconds"), ticker=pos["ticker"],
                    entry=round(pos["entry"], 4), exit=round(price, 4), shares=round(pos["shares"], 6),
                    pnl_usd=round(pnl, 2), pnl_pct=round(pct, 2), hours_held=round(hours, 1), reason=reason,
                    confidence=pos.get("confidence", ""), why=pos.get("why", "")))
    return f"SELL {pos['ticker']}: {price:,.2f} ({reason}), held {hours:.0f}h\nResult {_money(pnl)} ({pct:+.1f}%)"


def equity(st, quotes):
    total = st["cash"]
    for p in st["positions"]:
        q = quotes.get(p["ticker"])
        price = q["price"] if q else p["entry"]
        total += p["shares"] * price
    return total


def closed_stats():
    try:
        rows = list(csv.DictReader(open(TRADES_FILE)))
    except OSError:
        return 0, 0, 0.0
    wins = sum(1 for r in rows if float(r["pnl_usd"]) > 0)
    return len(rows), wins, sum(float(r["pnl_usd"]) for r in rows)


def closed_since(ts):
    try:
        with open(TRADES_FILE) as f:
            return [r for r in csv.DictReader(f) if r["closed"] > ts]
    except OSError:
        return []


def report_day(now):
    """The newest day whose report is due. Before SUMMARY_HOUR_UTC that is yesterday, so a late run still sends it."""
    return (now if now.hour >= SUMMARY_HOUR_UTC else now - timedelta(days=1)).strftime("%Y-%m-%d")


def daily_report(st, quotes, now):
    eq = equity(st, quotes)
    text = summary(st, quotes)
    if st.get("last_equity"):
        text = f"Since last report: {_money(eq - st['last_equity'])}\n" + text
    since = st.get("last_summary_ts") or (now - timedelta(hours=24)).isoformat(timespec="seconds")
    sold = closed_since(since)
    if sold:
        text += "\n\nSold since last report:\n" + "\n".join(
            f"{r['ticker']} {_money(float(r['pnl_usd']))} ({float(r['pnl_pct']):+.1f}%)" for r in sold)
    st["last_equity"] = round(eq, 2)
    st["last_summary_ts"] = now.isoformat(timespec="seconds")
    return text


def summary(st, quotes):
    eq = equity(st, quotes)
    ret = (eq / st["start_cash"] - 1) * 100
    line = f"Paper account: ${eq:,.0f} ({ret:+.2f}% since {st['started'][:10]})"
    spy = quotes.get("SPY")
    if spy and st.get("spy0"):
        line += f" | just holding SPY: {(spy['price'] / st['spy0'] - 1) * 100:+.2f}%"
    n, wins, realized = closed_stats()
    line += f"\nClosed trades: {n}" + (f", {wins} wins, realized {_money(realized)}" if n else "")
    if st["positions"]:
        parts = []
        for p in st["positions"]:
            q = quotes.get(p["ticker"])
            if q:
                parts.append(f"{p['ticker']} {(q['price'] / p['entry'] - 1) * 100:+.1f}%")
        line += f"\nOpen ({len(st['positions'])}): " + ", ".join(parts) if parts else ""
    return line


def step(calls, quotes, now=None):
    """Run one round: exits first, then waiting orders, then new entries. Returns (trade events, daily report or None)."""
    now = now or _now()
    st = load()
    events = []
    if st["spy0"] is None and quotes.get("SPY"):
        st["spy0"] = quotes["SPY"]["price"]

    down = {}
    for c in calls:
        if c["lean"] == "down" and CONF[c["confidence"]] >= CONF[EXIT_ON_DOWN_MIN_CONF]:
            down[c["ticker"]] = c
    up_tickers = {c["ticker"] for c in calls if c["lean"] == "up"}

    # 1. exits
    for pos in list(st["positions"]):
        t = pos["ticker"]
        q = quotes.get(t)
        if not market_open(t, q):
            continue                                        # cannot sell while the market is closed
        age_h = (now - datetime.fromisoformat(pos["opened"])).total_seconds() / 3600
        pct = (q["price"] / pos["entry"] - 1) * 100
        reason = None
        if pct <= -STOP_LOSS_PCT:
            reason = f"stop-loss {pct:.1f}%"
        elif t in down and t not in up_tickers:
            reason = f"AI warns DOWN ({down[t]['confidence']}): {down[t]['why']}"
        elif age_h >= HOLD_HOURS:
            reason = "24 h up"
        if reason:
            events.append(_close(st, pos, q["price"], reason, now))

    # 2. waiting buy orders
    for od in list(st["pending"]):
        age_h = (now - datetime.fromisoformat(od["created"])).total_seconds() / 3600
        q = quotes.get(od["ticker"])
        if age_h > PENDING_MAX_HOURS:
            st["pending"].remove(od)
            continue
        held = any(p["ticker"] == od["ticker"] for p in st["positions"])
        if held or od["ticker"] in down:
            st["pending"].remove(od)
        elif market_open(od["ticker"], q) and st["cash"] >= POSITION_USD and len(st["positions"]) < MAX_POSITIONS:
            st["pending"].remove(od)
            events.append(_open(st, od["ticker"], q["price"], od["confidence"], od["why"], now))

    # 3. new buy signals
    for c in calls:
        t = c["ticker"]
        if c["lean"] != "up" or CONF[c["confidence"]] < CONF[ENTRY_MIN_CONF] or c.get("priced_in") == "yes":
            continue
        if not tradable(t) or t in down:
            continue
        if any(p["ticker"] == t for p in st["positions"]) or any(p["ticker"] == t for p in st["pending"]):
            continue
        if len(st["positions"]) + len(st["pending"]) >= MAX_POSITIONS or st["cash"] < POSITION_USD:
            continue
        q = quotes.get(t)
        if not q or not q.get("price"):
            continue
        if market_open(t, q):
            events.append(_open(st, t, q["price"], c["confidence"], c["why"], now))
        else:
            st["pending"].append(dict(ticker=t, created=now.isoformat(timespec="seconds"),
                                      confidence=c["confidence"], why=c["why"]))
            events.append(f"QUEUED {t}: market closed, will buy at the open (AI says up, {c['confidence']})\n{c['why']}")

    # 4. one report a day
    report, day = None, report_day(now)
    if st["last_summary"] < day and (st["positions"] or closed_stats()[0]):
        report = daily_report(st, quotes, now)
        st["last_summary"] = day

    save(st)
    return events, report
