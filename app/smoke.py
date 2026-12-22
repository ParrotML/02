"""Run independent public read-only probes, with no simulator or database."""

import asyncio
import json
import sys

from app.collectors.base import Feeds
from app.state.market_state import MARKETS, Market


async def probe(seconds):
    s = Market()
    f = Feeds(s)
    await f.start()
    try:
        await asyncio.sleep(seconds)
        print(json.dumps(s.health(), indent=2))
        print(
            "BTC metadata",
            s.get("HL.meta"),
            "FX",
            s.fx(),
            "15m candles",
            len(s.candles[900]),
            "wallets",
            s.sample(),
        )
        return 0 if s.ready() and all(s.get(m + ".trade") for m in MARKETS) else 1
    finally:
        await f.stop()


if __name__ == "__main__":
    sys.exit(asyncio.run(probe(int(sys.argv[1]) if len(sys.argv) > 1 else 90)))
