"""Paper trader for Version 4.0 Trend-Pullback. No orders are ever placed; public data only."""
import csv, json, math, os, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

SYMS = ["BTCUSDT", "SOLUSDT"]
ARMS = [1.5, 2.0, 3.0]  # target in R; each is its own virtual account
START_EQ, RISK, MAXLEV = 100.0, 0.01, 3
FEE, SLIP = 0.0005, 0.0002  # per side
MIN_STOP, MAX_DAY, MAX_HOLD = 0.005, 2, 144  # 144 x 5m = 12h time exit
SRC = ["https://fapi.binance.com/fapi/v1/klines", "https://data-api.binance.vision/api/v3/klines"]
FUND_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
MIN_NOTIONAL = {"BTCUSDT": 100.0, "SOLUSDT": 5.0}  # exchange minimum order value; check current specs
STEP = {"BTCUSDT": 0.001, "SOLUSDT": 0.1}  # order size step; check current specs
SENT = {}
VARIANTS = [  # same signals, different account sizes / rules; each variant keeps its own accounts
    {"name": "v4.0", "sfx": "", "sweep": False, "eq": {"BTCUSDT": 100.0, "SOLUSDT": 100.0}},
    {"name": "v4.0·$500", "sfx": "|b500", "sweep": False, "eq": {"BTCUSDT": 500.0}},
    {"name": "v4.1", "sfx": "|v41", "sweep": True, "eq": {"BTCUSDT": 500.0, "SOLUSDT": 100.0}},
]
HEAD = {"v4.0": "v4.0 · $100 accounts", "v4.0·$500": "v4.0 · BTC at $500", "v4.1": "v4.1 · sweep required (BTC $500, SOL $100)"}
IV = {"5m": 300000, "15m": 900000, "1h": 3600000}


def kl(sym, iv, n):
    err = None
    for u in SRC:
        try:
            q = urllib.parse.urlencode({"symbol": sym, "interval": iv, "limit": n})
            req = urllib.request.Request(u + "?" + q, headers={"User-Agent": "paper/1"})
            d = json.loads(urllib.request.urlopen(req, timeout=20).read())
            now = time.time() * 1000
            return [[int(x[0])] + [float(v) for v in x[1:6]] for x in d if int(x[0]) + IV[iv] <= now], u
        except Exception as e:
            err = e
    raise RuntimeError(err)


def funding(sym):
    try:
        q = urllib.parse.urlencode({"symbol": sym, "limit": 100})
        req = urllib.request.Request(FUND_URL + "?" + q, headers={"User-Agent": "paper/1"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read())
        return {int(x["fundingTime"]): float(x["fundingRate"]) for x in d}
    except Exception:
        return None


def sentiment():
    """Crypto Fear & Greed Index (daily). Logged for analysis only; it never changes a trade."""
    try:
        req = urllib.request.Request("https://api.alternative.me/fng/?limit=1", headers={"User-Agent": "paper/1"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read())["data"][0]
        return {"fng": int(d["value"]), "fng_label": d["value_classification"]}
    except Exception:
        return None


def skip(a, sym, r, t, s, ctx, why):
    a.setdefault("skips", []).append({"sym": sym, "v": a.get("v", "v4.0"), "arm": r, "t": t, "side": "L" if s > 0 else "S", "why": why, "ctx": ctx})


def swept(c15, w, c, side):
    """Liquidity sweep: the pullback window broke the prior 4h swing extreme, and price is back inside it."""
    prior = [x for x in c15 if x[0] + 900000 <= w[0][0]][-16:]
    if len(prior) < 8:
        return False
    if side > 0:
        lvl = min(x[3] for x in prior)
        return min(x[3] for x in w) < lvl < c[4]
    lvl = max(x[2] for x in prior)
    return max(x[2] for x in w) > lvl > c[4]


def ema(v, n):
    if len(v) < n:
        return None
    k = 2 / (n + 1)
    e = sum(v[:n]) / n
    for x in v[n:]:
        e = x * k + e * (1 - k)
    return e


def signal(c5, c15, c1, i):
    """Candles are [t,o,h,l,c,v]. Uses only data closed at or before candle i."""
    if i < 30:
        return None
    t = c5[i][0] + 300000
    e20 = ema([x[4] for x in c1 if x[0] + 3600000 <= t], 20)
    e50 = ema([x[4] for x in c1 if x[0] + 3600000 <= t], 50)
    e15 = ema([x[4] for x in c15 if x[0] + 900000 <= t], 20)
    if None in (e20, e50, e15):
        return None
    day = c5[i][0] // 86400000
    d = [x for x in c5[: i + 1] if x[0] // 86400000 == day]
    vw = sum((x[2] + x[3] + x[4]) / 3 * x[5] for x in d) / max(sum(x[5] for x in d), 1e-9)
    c, p, w = c5[i], c5[i - 1], c5[i - 12 : i + 1]
    atr = sum(max(c5[j][2] - c5[j][3], abs(c5[j][2] - c5[j - 1][4]), abs(c5[j][3] - c5[j - 1][4])) for j in range(i - 13, i + 1)) / 14
    ctx = {"e20": round(e20, 2), "e50": round(e50, 2), "e15": round(e15, 2), "vwap": round(vw, 2), "atr": round(atr, 4)}
    if e20 > e50 and c[4] > vw:  # long only
        sw = max(x[2] for x in c5[i - 6 : i])
        if min(x[3] for x in w) <= max(vw, e15) * 1.001 and c[4] > sw and p[4] <= sw:
            return (1, min(x[3] for x in w) - 0.25 * atr, dict(ctx, sweep=swept(c15, w, c, 1)))
    if e20 < e50 and c[4] < vw:  # short only
        sw = min(x[3] for x in c5[i - 6 : i])
        if max(x[2] for x in w) >= min(vw, e15) * 0.999 and c[4] < sw and p[4] >= sw:
            return (-1, max(x[2] for x in w) + 0.25 * atr, dict(ctx, sweep=swept(c15, w, c, -1)))
    return None


def step(a, sym, r, c, sig, fund):
    day = c[0] // 86400000
    if a["day"] != day:
        a["day"], a["n"] = day, 0
    p, a["pending"] = a["pending"], None
    if p and not a["open"] and a["n"] < MAX_DAY:  # enter at this candle's open
        s = p["s"]
        ent = c[1] * (1 + SLIP * s)
        rk = abs(ent - p["stop"])
        ts, cx = p.get("ts", c[0]), p.get("ctx", {})
        if rk / ent < MIN_STOP:
            skip(a, sym, r, ts, s, cx, "tight_stop")
        else:
            q = min(a["eq"] * RISK / rk, a["eq"] * MAXLEV / ent)
            q = math.floor(q / STEP[sym] + 1e-9) * STEP[sym]
            if q * ent >= MIN_NOTIONAL[sym]:
                a["open"] = {"s": s, "ent": ent, "stop": p["stop"], "tgt": ent + s * rk * r, "q": q, "rk": q * rk, "t0": c[0], "k": 0, "ts": ts, "ctx": cx, "stopd": round(rk / ent * 100, 3)}
                a["n"] += 1
            else:
                skip(a, sym, r, ts, s, cx, "below_min_size")
    o = a["open"]
    if o:
        o["k"] += 1
        s, ex = o["s"], None
        if (c[3] <= o["stop"]) if s > 0 else (c[2] >= o["stop"]):
            ex = (o["stop"], "stop")  # stop wins if both hit in one candle
        elif (c[2] >= o["tgt"]) if s > 0 else (c[3] <= o["tgt"]):
            ex = (o["tgt"], "target")
        elif o["k"] >= MAX_HOLD:
            ex = (c[4], "time")
        if ex:
            px = ex[0] * (1 - SLIP * s)
            fr = sum(v for t, v in fund.items() if o["t0"] < t <= c[0] + 300000)  # longs pay positive funding
            fee, fnd = FEE * o["q"] * (o["ent"] + px), s * fr * o["q"] * o["ent"]
            pnl = (px - o["ent"]) * s * o["q"] - fee - fnd
            a["eq"] += pnl
            a["log"].append({"sym": sym, "v": a.get("v", "v4.0"), "arm": r, "side": "L" if s > 0 else "S", "ts": o.get("ts"), "t0": o["t0"], "t1": c[0] + 300000, "ent": round(o["ent"], 4), "stop": round(o["stop"], 4), "tgt": round(o["tgt"], 4), "px": round(px, 4), "q": o["q"], "notional": round(o["q"] * o["ent"], 2), "risk": round(o["rk"], 2), "pnl": round(pnl, 4), "fee": round(fee, 4), "fund": round(fnd, 4), "r": round(pnl / o["rk"], 3), "why": ex[1], "eq": round(a["eq"], 2), "held_min": o["k"] * 5, "stopd": o.get("stopd"), "ctx": o.get("ctx", {})})
            a["open"] = None
    if sig:
        if a["open"] or a["n"] >= MAX_DAY:
            skip(a, sym, r, c[0] + 300000, sig[0], sig[2], "in_trade" if a["open"] else "daily_cap")
        else:
            a["pending"] = {"s": sig[0], "stop": sig[1], "ctx": sig[2], "ts": c[0] + 300000}


def write_csv(st):
    pht = lambda ms: datetime.fromtimestamp(ms / 1000, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") if ms else ""
    for name, key, tcols in (("trades.csv", "log", ("ts", "t0", "t1")), ("signals.csv", "skips", ("t",))):
        rows = []
        for a in st["acc"].values():
            for x in a.get(key, []):
                d = {k: v for k, v in x.items() if k != "ctx"}
                d.update(x.get("ctx", {}))
                for tc in tcols:
                    d[tc + "_pht"] = pht(d.get(tc))
                rows.append(d)
        rows.sort(key=lambda d: d.get("t1", d.get("t", 0)))
        cols = []
        for d in rows:
            cols += [k for k in d if k not in cols]
        with open(name, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols or ["empty"], extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)


def page(st, full=False):
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M PHT")
    cards, allt, last_v = "", [], None
    fo = st.get("fund_ok", {})
    fund_note = "funding included" if fo and all(fo.values()) else "funding unavailable from this server"
    for k, a in sorted(st["acc"].items(), key=lambda kv: (kv[1].get("v", "v4.0"), kv[0])):
        gv = a.get("v", "v4.0")
        if gv != last_v:
            cards += f"<h4>{HEAD.get(gv, gv)}</h4>"
            last_v = gv
        L = a["log"]
        allt += L
        n, w, nr = len(L), sum(1 for x in L if x["r"] > 0), sum(x["r"] for x in L)
        pts = [0]
        for x in L:
            pts.append(pts[-1] + x["r"])
        lo, span = min(pts), (max(pts) - min(pts)) or 1
        poly = " ".join(f"{i * 100 / max(len(pts) - 1, 1):.1f},{28 - (v - lo) * 26 / span:.1f}" for i, v in enumerate(pts))
        o = a["open"]
        op = f"OPEN {'long' if o['s'] > 0 else 'short'} @ {o['ent']:.2f}" if o else "flat"
        sym, r = k.split("|")[:2]
        cards += f"<div class=c><b>{sym} · {r}R target</b><small>{op}</small><p>${a['eq']:,.2f} · {n} trades · win {100 * w / n if n else 0:.0f}% · net {nr:+.1f}R · avg {nr / n if n else 0:+.2f}R</p><svg viewBox='0 0 100 30' preserveAspectRatio=none><polyline points='{poly}' fill=none stroke=#4a90d9 stroke-width=1.5 vector-effect=non-scaling-stroke /></svg></div>"
    rows = "".join(
        f"<tr><td>{datetime.fromtimestamp(x['t1'] / 1000, timezone(timedelta(hours=8))).strftime('%m-%d %H:%M')}</td><td>{x['sym'][:3]} {x['side']} {x.get('v', 'v4.0')}</td><td>{x['arm']}R</td><td>{x['r']:+.2f}R</td><td>{x['why']}</td></tr>"
        for x in sorted(allt, key=lambda x: -x["t1"])[:20]
    )
    pt = lambda ms: datetime.fromtimestamp(ms / 1000, timezone(timedelta(hours=8))).strftime("%m-%d %H:%M")
    if full:
        fr_ = "".join(
            f"<tr><td>{pt(x['t1'])}</td><td>{x['sym'][:3]} {x['side']} {x['arm']}R {x.get('v', 'v4.0')}</td><td>{x['ent']}→{x['px']}</td><td>{x['r']:+.2f}R</td><td>{x.get('pnl', 0):+.2f}</td><td>{x.get('fee', 0):.3f}/{x.get('fund', 0):+.3f}</td><td>{x['why']}</td><td>{x.get('ctx', {}).get('fng', '-')}</td></tr>"
            for x in sorted(allt, key=lambda x: -x["t1"])
        )
        sk = sorted([x for a in st["acc"].values() for x in a.get("skips", [])], key=lambda x: -x["t"])[:150]
        sr = "".join(f"<tr><td>{pt(x['t'])}</td><td>{x['sym'][:3]} {x['side']} {x['arm']}R {x.get('v', 'v4.0')}</td><td>{x['why']}</td></tr>" for x in sk)
        tbl = f"<h4>All {len(allt)} closed trades</h4><div style='overflow-x:auto'><table style='min-width:560px'><tr><td>Exit</td><td>Trade</td><td>Entry→exit</td><td>R</td><td>$</td><td>Fee/fund</td><td>Why</td><td>F&amp;G</td></tr>{fr_ or '<tr><td>None yet</td></tr>'}</table></div><h4>Skipped signals (latest 150)</h4><table>{sr or '<tr><td>None yet</td></tr>'}</table><p><small>Full details: trades.csv and signals.csv in the repo.</small></p>"
    else:
        tbl = f"<h4>Last 20 closed trades</h4><table>{rows or '<tr><td>No closed trades yet</td></tr>'}</table>"
    return f"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><meta http-equiv=refresh content=300><title>Paper trader</title>
<style>body{{font:15px system-ui;margin:12px;background:#fff;color:#111}}.c{{border:1px solid #8884;border-radius:10px;padding:10px;margin:8px 0}}small{{float:right;opacity:.7}}p{{margin:6px 0}}svg{{width:100%;height:40px}}table{{width:100%;border-collapse:collapse;font-size:13px}}td{{padding:4px;border-bottom:1px solid #8883}}@media(prefers-color-scheme:dark){{body{{background:#111;color:#eee}}}}</style></head><body>
<h3>Paper trader · v4.0 vs v4.1</h3><p><a href=index.html>Dashboard</a> · <a href=all.html>All trades &amp; skipped signals</a></p><small>Updated {now} · data: {st.get('src', '-').split('/')[2]}</small>{'' if full else cards}{tbl}
<p><small>Simulation only. virtual accounts ($100; BTC also $500), fees 0.05% + slippage 0.02% per side, order size limits applied, {fund_note}. Fear &amp; Greed is logged only, not used for trading.</small></p></body></html>"""


def main():
    st = json.load(open("state.json")) if os.path.exists("state.json") else {"last": {}, "acc": {}}
    SENT.update(st.get("sent", {}))
    SENT.update(sentiment() or {})
    st["sent"] = dict(SENT)
    for sym in SYMS:
        for v in VARIANTS:
            for r in ARMS if sym in v["eq"] else []:
                st["acc"].setdefault(f"{sym}|{r}{v['sfx']}", {"v": v["name"], "eq": v["eq"][sym], "day": 0, "n": 0, "open": None, "pending": None, "log": []})
        c5, st["src"] = kl(sym, "5m", 600)
        c15, _ = kl(sym, "15m", 200)
        c1, _ = kl(sym, "1h", 150)
        f = funding(sym)
        fd = st.setdefault("fund", {}).setdefault(sym, {})
        if f:
            fd.update({str(k): v for k, v in f.items()})
            for k in sorted(fd, key=int)[:-100]:
                del fd[k]
        st.setdefault("fund_ok", {})[sym] = bool(fd)
        fdi = {int(k): v for k, v in fd.items()}
        last = st["last"].get(sym)
        if last is not None:
            for i, c in enumerate(c5):
                if c[0] > last:
                    sig = signal(c5, c15, c1, i)
                    if sig:
                        rs = [v for t, v in sorted(fdi.items()) if t <= c[0]]
                        sig[2].update({"fng": SENT.get("fng"), "fng_label": SENT.get("fng_label"), "fr": rs[-1] if rs else None})
                    for v in VARIANTS:
                        if sym in v["eq"]:
                            sg = sig if sig and (sig[2]["sweep"] or not v["sweep"]) else None
                            for r in ARMS:
                                step(st["acc"][f"{sym}|{r}{v['sfx']}"], sym, r, c, sg, fdi)
        st["last"][sym] = c5[-1][0]
    json.dump(st, open("state.json", "w"))
    open("index.html", "w").write(page(st))
    open("all.html", "w").write(page(st, True))
    write_csv(st)


if __name__ == "__main__":
    main()
