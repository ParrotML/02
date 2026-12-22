from collections import deque

from .base import num, quote, side, update


def contract(meta):
    i, btc = next((i, a) for i, a in enumerate(meta["universe"]) if a["name"] == "BTC")
    tiers = dict(meta.get("marginTables", [])).get(btc.get("marginTableId"))
    if tiers:
        levels = [
            (float(t["lowerBound"]), int(t["maxLeverage"]))
            for t in tiers["marginTiers"]
        ]
    elif btc.get("marginTableId", 0) < 50:
        levels = [(0, int(btc["maxLeverage"]))]
    else:
        raise ValueError("missing tiers")
    if (
        not 0 <= int(btc["szDecimals"]) <= 6
        or any(cap <= 0 for _, cap in levels)
        or levels[0][0] != 0
        or any(a[0] >= b[0] or a[1] < b[1] for a, b in zip(levels, levels[1:]))
    ):
        raise ValueError("invalid tiers")
    return i, dict(
        decimals=int(btc["szDecimals"]), leverage=int(btc["maxLeverage"]), tiers=levels
    )


def ctx(s, d):
    update(
        s,
        "HL",
        d,
        dict(
            openInterest="oi",
            funding="funding",
            markPx="mark",
            oraclePx="oracle",
            midPx="context_mid",
            premium="premium",
        ),
    )
    if d.get("impactPxs"):
        s.put("HL.impact", d["impactPxs"])


def parse(s, msg):
    c = msg["channel"]
    d = msg.get("data")
    if c == "trades":
        for x in d:
            if x["coin"] == "BTC":
                s.trade(
                    "HL",
                    x["time"] / 1000,
                    x["tid"],
                    x["px"],
                    x["sz"],
                    side(x["side"]),
                    x.get("users") or [],
                )
    elif c == "l2Book":
        levels = d.get("levels") or [[], []]
        s.book(
            *[
                [(float(x["px"]), float(x["sz"]), int(x["n"])) for x in row]
                for row in levels
            ],
            d["time"] / 1000,
        )
    elif c == "bbo":
        a, b = d.get("bbo") or (None, None)
        quote(s, "HL.mid", (a or {}).get("px"), (b or {}).get("px"), d["time"] / 1000)
    elif c == "activeAssetCtx":
        ctx(s, d["ctx"])
    elif c == "candle":
        s.candle(d, 60 if d["i"] == "1m" else 900)


def start(f):
    s = f.s
    subs = [
        dict(type=k, coin="BTC") for k in ("trades", "bbo", "l2Book", "activeAssetCtx")
    ] + [dict(type="candle", coin="BTC", interval=i) for i in ("1m", "15m")]
    f.stream(
        "HL",
        "wss://api.hyperliquid.xyz/ws",
        ["HL"],
        [dict(method="subscribe", subscription=sub) for sub in subs],
        parse,
        dict(method="ping"),
        35,
    )

    async def meta():
        s.put("HL.meta", contract(await f.info("meta"))[1])

    async def context():
        a, b = await f.info("metaAndAssetCtxs")
        i, m = contract(a)
        s.put("HL.meta", m)
        ctx(s, b[i])

    async def spot():
        a = await f.info("spotMeta")
        names = {t["index"]: t["name"] for t in a["tokens"]}
        s.put(
            "HL.UBTC",
            next(
                "@" + str(x["index"])
                for x in a["universe"]
                if [names[k] for k in x["tokens"]] == ["UBTC", "USDC"]
            ),
        )

    async def history():
        now = int(s.clock() * 1000)
        data = await f.info("fundingHistory", coin="BTC", startTime=now - 500 * 3600000)
        for x in data:
            s.funding[round(x["time"] / 3600000) * 3600] = float(x["fundingRate"])
        s.funding = dict(sorted(s.funding.items())[-510:])

    async def candles(interval, name):
        end = int(s.clock() * 1000)
        n = (
            (800 if interval == 900 else 240)
            if not getattr(s, "loaded_" + name, False)
            or (
                interval == 900
                and (
                    len(s.candles[interval]) < 700
                    or int(s.clock() // 900) * 900 - 1800 not in s.candles[interval]
                )
            )
            else 6
        )
        rows = await f.info(
            "candleSnapshot",
            req=dict(
                coin="BTC",
                interval=name,
                startTime=end - interval * 1000 * n,
                endTime=end,
            ),
        )
        if not rows:
            raise ValueError()
        for x in rows:
            s.candle(x, interval, False)
        setattr(s, "loaded_" + name, True)

    async def wallets():
        users = s.cohort()
        if not users:
            return False

        def last(u):
            return s.positions[u][-1]["time"] if s.positions.get(u) else 0

        u = min(users, key=last)
        if s.clock() - last(u) < 58:
            return False
        data = await f.info("clearinghouseState", user=u)
        p = next(
            (
                x["position"]
                for x in data["assetPositions"]
                if x["position"]["coin"] == "BTC"
            ),
            {},
        )
        s.positions.setdefault(u, deque(maxlen=2)).append(
            dict(
                time=s.clock(),
                size=float(p.get("szi", 0)),
                entry=num(p.get("entryPx")),
                liq=num(p.get("liquidationPx")),
                leverage=p.get("leverage"),
                pnl=num(p.get("unrealizedPnl")),
            )
        )

    for name, delay, fn in [
        ("meta", 21600, meta),
        ("context", 45, context),
        ("15m", 180, lambda: candles(900, "15m")),
        ("1m", 180, lambda: candles(60, "1m")),
        ("funding", 180, history),
        ("spot", 21600, spot),
        ("wallet", 1.7, wallets),
    ]:
        f.poll("HL.rest." + name, delay, fn)
