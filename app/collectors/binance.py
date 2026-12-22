from .base import quote


def parse(s, msg, perp=False):
    d = msg.get("data", msg)
    k = d.get("e")
    m = "BN.P" if perp else "BN.S"
    ts = d["E"] / 1000 if d.get("E") else s.clock()
    if k == "aggTrade":
        s.trade(
            m,
            d["T"] / 1000,
            d["a"],
            d["p"],
            d["q"],
            -1 if d["m"] is True else 1 if d["m"] is False else None,
        )
    elif k == "markPriceUpdate":
        s.put(m + ".mark", float(d["p"]), ts)
        s.put(m + ".index", float(d["i"]), ts)
        if h := s.get("BN.interval", 86400):
            s.put(m + ".funding", float(d["r"]) / h, ts)
    elif k == "forceOrder":
        x = d["o"]
        sign = {"SELL": 1, "BUY": -1}.get(x["S"])
        if sign and s.minute <= x["T"] / 1000 < s.minute + 60:
            s.liquidations[m] += sign * float(x["z"])
    elif "b" in d:
        quote(
            s,
            {"USDCUSDT": "q.fx", "BTCUSDC": m + ".usdc"}.get(d["s"], m + ".mid"),
            d["b"],
            d["a"],
            ts,
        )


def start(f):
    f.stream(
        "BN.S",
        "wss://stream.binance.com:9443/stream?streams=btcusdt@aggTrade/btcusdt@bookTicker/btcusdc@bookTicker/usdcusdt@bookTicker",
        ["BN.S"],
        [],
        parse,
    )
    f.stream(
        "BN.P",
        "wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade/btcusdt@markPrice@1s/btcusdt@forceOrder",
        ["BN.P"],
        [],
        lambda s, d: parse(s, d, True),
    )
    url = "https://fapi.binance.com/fapi/v1/"

    async def oi():
        d = await f.get(url + "openInterest", symbol="BTCUSDT")
        f.s.put("BN.P.oi", float(d["openInterest"]), d["time"] / 1000)

    async def interval():
        d = await f.get(url + "fundingRate", symbol="BTCUSDT", limit=2)
        f.s.put("BN.interval", (d[-1]["fundingTime"] - d[-2]["fundingTime"]) / 3600000)

    async def usdc():
        d = await f.get(url + "ticker/bookTicker", symbol="BTCUSDC")
        quote(f.s, "BN.P.usdc", d["bidPrice"], d["askPrice"])

    f.poll("BN.oi.rest", 30, oi)
    f.poll("BN.rate.rest", 3600, interval)
    f.poll("BN.usdc.rest", 30, usdc)
