from .base import quote, side, update


class Parser:
    def __init__(self, m):
        self.m = m
        self.ticker = None

    def reset(self):
        self.ticker = None

    def __call__(self, s, msg):
        topic = msg.get("topic", "").split(".")[0]
        d = msg.get("data")
        m = self.m
        if topic == "publicTrade":
            for x in d:
                s.trade(m, x["T"] / 1000, x["i"], x["p"], x["v"], side(x["S"]))
        elif topic == "orderbook":
            if d.get("b") and d.get("a"):
                quote(s, m + ".mid", d["b"][0][0], d["a"][0][0], msg["ts"] / 1000)
        elif topic == "tickers":
            if msg["type"] == "snapshot":
                self.ticker = {}
            if self.ticker is None:
                return
            self.ticker.update(d)
            t = self.ticker
            ts = msg["ts"] / 1000
            update(
                s,
                m,
                d,
                dict(markPrice="mark", indexPrice="index", openInterest="oi"),
                ts,
            )
            if "bid1Price" in t:
                quote(s, m + ".mid", t["bid1Price"], t.get("ask1Price"), ts)
            if "fundingRate" in t and (
                h := t.get("fundingIntervalHour") or s.get("BY.interval", 86400)
            ):
                s.put(m + ".funding", float(t["fundingRate"]) / float(h), ts)
        elif topic == "allLiquidation":
            for x in d:
                if (sign := side(x["S"])) and s.minute <= x["T"] / 1000 < s.minute + 60:
                    s.liquidations[m] += sign * float(x["v"])


def start(f):
    for kind, m in [("linear", "BY.P"), ("spot", "BY.S")]:
        p = Parser(m)
        topics = ["publicTrade", "tickers"] + (
            ["allLiquidation"] if kind == "linear" else ["orderbook.1"]
        )
        f.stream(
            m,
            "wss://stream.bybit.com/v5/public/" + kind,
            [m],
            [dict(op="subscribe", args=[k + ".BTCUSDT" for k in topics])],
            p,
            dict(op="ping"),
            20,
            p.reset,
        )

    async def interval():
        d = await f.get(
            "https://api.bybit.com/v5/market/instruments-info",
            category="linear",
            symbol="BTCUSDT",
        )
        f.s.put("BY.interval", float(d["result"]["list"][0]["fundingInterval"]) / 60)

    f.poll("BY.instrument.rest", 21600, interval)
