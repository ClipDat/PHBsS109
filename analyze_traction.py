"""
analyze_traction.py - run on your Mac after `git pull`:   python3 analyze_traction.py
Reads traction_research.csv and shows which discovery-time features go with
coins that later took off (peak >= 2x and not a rug).
Needs no extra packages. Be honest about sample size: under ~200 coins,
treat everything as a hint, not a rule.
"""

import csv
import sys

FILE = sys.argv[1] if len(sys.argv) > 1 else "traction_research.csv"
NUM = ["age_h", "liq", "fdv", "vol24", "tx24", "buyers24", "c1", "c6", "c24",
       "vol_liq", "buy_sell6", "liq_fdv"]


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load():
    rows = list(csv.DictReader(open(FILE)))
    for r in rows:
        for k in list(r):
            if k in ("network", "src", "name", "addr", "found_at", "ended_by"):
                continue
            r[k] = f(r[k])
        liq, vol, fdv = r.get("liq"), r.get("vol24"), r.get("fdv")
        r["vol_liq"] = vol / liq if liq and vol is not None else None
        b, s = r.get("buys6"), r.get("sells6")
        r["buy_sell6"] = b / max(s, 1) if b is not None and s is not None else None
        r["liq_fdv"] = liq / fdv if liq and fdv else None
    return rows


def rate(rows):
    n = len(rows)
    t = sum(r["took_off"] or 0 for r in rows)
    return n, t, (t / n if n else 0)


def main():
    rows = [r for r in load() if r.get("took_off") is not None]
    n, t, base = rate(rows)
    print(f"{n} finished coins | took off (>=2x, no rug): {t} = {base * 100:.1f}% "
          f"| rugged/dead: {sum(r['rug'] or 0 for r in rows)} "
          f"| ended 'held a gain': {sum(r['held_gain'] or 0 for r in rows)}")
    if n < 40:
        print("Too few coins yet. Let it collect for a week or two, then rerun.")
        return
    for src in ("hot", "new"):
        sub = [r for r in rows if r["src"] == src]
        if sub:
            a, b, c = rate(sub)
            print(f"  source {src}: {a} coins, {b} took off ({c * 100:.1f}%)")
    print("\nBy network:")
    for net in sorted({r["network"] for r in rows}):
        a, b, c = rate([r for r in rows if r["network"] == net])
        print(f"  {net:7s} {a:4d} coins  {c * 100:5.1f}% took off")

    print("\nFeature quartiles (lift = takeoff rate / overall rate; >1.5 or <0.6 on 30+ coins is interesting):")
    for k in NUM:
        vals = sorted(((r[k], r) for r in rows if r.get(k) is not None), key=lambda x: x[0])
        if len(vals) < 40:
            continue
        q = len(vals) // 4
        print(f"  {k}")
        for i in range(4):
            part = vals[i * q:(i + 1) * q] if i < 3 else vals[3 * q:]
            a, b, c = rate([r for _, r in part])
            lo, hi = part[0][0], part[-1][0]
            lift = c / base if base else 0
            flag = "  <==" if a >= 30 and (lift >= 1.5 or lift <= 0.6) else ""
            print(f"    {lo:>14,.2f} .. {hi:>14,.2f} : {a:3d} coins, {c * 100:5.1f}% took off, lift {lift:4.2f}{flag}")
    print("\nCaution: many features are linked (high volume goes with high liquidity), "
          "and a pattern found here must be re-checked on NEW coins before you trust it.")


if __name__ == "__main__":
    main()
