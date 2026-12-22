from .base import quote, side, update


def parse(s, msg):
    for d in msg.get("data", []):
        c = msg["arg"]["channel"]
        m = "OK.P" if d["instId"].endswith("SWAP") else "OK.S"
        ts = int(d["ts"]) / 1000
        if c == "trades":
            factor = 1 if m == "OK.S" else s.get("OK.contract", 86400)
            if factor:
                s.trade(
                    m,
                    ts,
                    d["tradeId"],
                    d["px"],
                    float(d["sz"]) * factor,
                    side(d["side"]),
                )
        elif c == "tickers":
            quote(s, m + ".mid", d["bidPx"], d["askPx"], ts)
        elif c == "funding-rate":
            h = (int(d["nextFundingTime"]) - int(d["fundingTime"])) / 3600000
            if h > 0:
                s.put(m + ".funding", float(d["fundingRate"]) / h, ts)
        else:
            update(s, m, d, dict(oiCcy="oi", markPx="mark"), ts)


def start(f):
    swap = "BTC-USDT-SWAP"
    args = [
        dict(instId=i, channel=c)
        for i in ("BTC-USDT", swap)
        for c in ["trades", "tickers"]
        + (["open-interest", "funding-rate", "mark-price"] if i == swap else [])
    ]
    f.stream(
        "OK",
        "wss://ws.okx.com:8443/ws/v5/public",
        ["OK.S", "OK.P"],
        [dict(op="subscribe", args=args)],
        parse,
        "ping",
        22,
    )

    async def contract():
        url = "https://www.okx.com/api/v5/public/instruments"
        d = (await f.get(url, instType="SWAP", instId=swap))["data"][0]
        if d["ctValCcy"] != "BTC":
            raise ValueError()
        f.s.put("OK.contract", float(d["ctVal"]) * float(d.get("ctMult") or 1))
        f.s.put(
            "OK.products",
            [
                x["instId"]
                for x in (await f.get(url, instType="SPOT"))["data"]
                if x["instId"].startswith("BTC-USD")
            ],
        )

    f.poll("OK.instrument.rest", 21600, contract)
