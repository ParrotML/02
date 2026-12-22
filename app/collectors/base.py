import asyncio
import json
import random
import time

import httpx
import websockets

from app.state.market_state import num


def side(s):
    return {
        "B": 1,
        "A": -1,
        "Buy": 1,
        "Sell": -1,
        "buy": 1,
        "sell": -1,
        "BUY": 1,
        "SELL": -1,
    }.get(s)


def quote(s, k, a, b, ts=None):
    a, b = num(a), num(b)
    s.put(k, (a + b) / 2 if a and b and 0 < a < b else None, ts)


def update(s, m, d, mapping, ts=None):
    for k, name in mapping.items():
        if k in d:
            s.put(m + "." + name, num(d[k]), ts)


class Feeds:
    def __init__(self, s):
        self.s = s
        self.tasks = []
        self.client = httpx.AsyncClient(
            timeout=10, limits=httpx.Limits(max_connections=8)
        )
        self.limit = asyncio.Lock()
        self.next = 0

    async def info(self, kind, **args):
        async with self.limit:
            await asyncio.sleep(max(0, self.next - time.monotonic()))
            self.next = time.monotonic() + (
                0.4 if kind == "clearinghouseState" else 1.2
            )
        r = await self.client.post(
            "https://api.hyperliquid.xyz/info", json=dict(type=kind, **args)
        )
        self.s.advance()
        return r.raise_for_status().json()

    async def get(self, url, **params):
        response = await self.client.get(url, params=params)
        self.s.advance()
        return response.raise_for_status().json()

    def poll(self, key, delay, fn):
        async def loop():
            while True:
                try:
                    if await fn() is not False:
                        self.s.put(key, True)
                except Exception as e:
                    self.s.fail(key, type(e).__name__)
                    await asyncio.sleep(min(60, max(delay, 5)))
                    continue
                await asyncio.sleep(delay)

        self.tasks.append(asyncio.create_task(loop()))

    def stream(self, key, url, markets, subs, parse, ping=None, period=30, reset=None):
        s = self.s
        for m in markets:
            s.streams[m] = key

        async def loop():
            retries = 0
            gap = None
            while True:
                start = time.monotonic()
                try:
                    async with websockets.connect(
                        url,
                        max_queue=32,
                        max_size=2**21,
                        open_timeout=12,
                        close_timeout=3,
                        ping_interval=20,
                        ping_timeout=15,
                    ) as ws:
                        if reset:
                            reset()
                        for msg in subs:
                            await ws.send(json.dumps(msg))
                        due = time.monotonic() + period
                        pending = False
                        while True:
                            if ping and time.monotonic() >= due:
                                if pending:
                                    raise TimeoutError("pong")
                                await ws.send(
                                    ping if isinstance(ping, str) else json.dumps(ping)
                                )
                                pending = True
                                due = time.monotonic() + period
                            try:
                                raw = await asyncio.wait_for(
                                    ws.recv(),
                                    timeout=min(50, max(0.1, due - time.monotonic()))
                                    if ping
                                    else 50,
                                )
                            except TimeoutError:
                                if ping and time.monotonic() >= due:
                                    continue
                                raise
                            s.advance()
                            if gap is not None:
                                s.gaps.append((gap, s.clock(), key))
                                gap = None
                                s.loss.update(markets)
                            s.put(key + ".pulse", True)
                            if raw == "pong":
                                pending = False
                                continue
                            d = json.loads(raw)
                            if (
                                d.get("channel") == "pong"
                                or d.get("op") in ("ping", "pong")
                                or d.get("ret_msg") == "pong"
                            ):
                                pending = False
                                continue
                            if (
                                d.get("event") == "error"
                                or d.get("success") is False
                                or d.get("type") == "error"
                                or d.get("channel") == "error"
                                or "code" in d
                                and "msg" in d
                            ):
                                raise ValueError("subscription rejected")
                            parse(s, d)
                            if time.monotonic() - start > 60:
                                retries = 0
                            await asyncio.sleep(0)
                except Exception as e:
                    s.last.pop(key + ".pulse", None)
                    s.fail(key + ".pulse", f"{type(e).__name__} · reconnecting")
                    s.loss.update(markets)
                    for m in markets:
                        s.last.pop(m + ".trade", None)
                        if m == "HL":
                            for k in ("HL.book", "HL.mid", "HL.15m"):
                                s.last.pop(k, None)
                    delay = random.uniform(1, min(30, 2 ** min(5, retries + 1)))
                    retries += 1
                    if gap is None:
                        gap = s.clock()
                    await asyncio.sleep(delay)

        self.tasks.append(asyncio.create_task(loop()))

    async def start(self):
        from . import binance, bybit, coinbase, hyperliquid, okx

        for m in (hyperliquid, binance, bybit, coinbase, okx):
            m.start(self)

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.client.aclose()
