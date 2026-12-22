from datetime import datetime

from .base import quote, side


def parse(s, d):
    k = d["type"]
    if k not in ("match", "ticker", "heartbeat"):
        return
    ts = datetime.fromisoformat(d["time"]).timestamp()
    coin = d["product_id"].split("-")[0]
    if k == "match" and coin == "BTC" and (sign := side(d["side"])):
        s.trade("CB.S", ts, d["trade_id"], d["price"], d["size"], -sign)
    elif k == "ticker":
        quote(
            s,
            "CB.S.mid" if coin == "BTC" else coin + ".fx",
            d.get("best_bid"),
            d.get("best_ask"),
            ts,
        )
    elif k == "heartbeat":
        s.put("CB.heartbeat", True, ts)


def start(f):
    url = "wss://ws-feed.exchange.coinbase.com"
    f.stream(
        "CB.S",
        url,
        ["CB.S"],
        [
            dict(
                type="subscribe",
                product_ids=["BTC-USD"],
                channels=["matches", "ticker", "heartbeat"],
            )
        ],
        parse,
    )
    active = set()

    async def discover():
        for x in await f.get("https://api.exchange.coinbase.com/products"):
            product = x["id"]
            if (
                product in ("USDT-USD", "USDC-USD")
                and x["status"] == "online"
                and product not in active
            ):
                f.stream(
                    "CB." + product,
                    url,
                    [],
                    [
                        dict(
                            type="subscribe",
                            product_ids=[product],
                            channels=["ticker", "heartbeat"],
                        )
                    ],
                    parse,
                )
                active.add(product)

    f.poll("CB.products.rest", 21600, discover)
