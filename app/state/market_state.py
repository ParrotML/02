"""Event time and receipt time are UTC seconds. Never reopen a sealed bucket."""

import math
import time
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass

HL = "HL"
SPOTS = ("BN.S", "BY.S", "OK.S", "CB.S")
PERPS = ("BN.P", "BY.P", "OK.P")
MARKETS = (HL, *SPOTS, *PERPS)
TTL = {
    "book": 6,
    "mid": 15,
    "mark": 75,
    "oracle": 75,
    "funding": 180,
    "oi": 100,
    "meta": 86400,
    "trade": 120,
    "1m": 120,
    "15m": 180,
    "fx": 120,
    "pulse": 65,
    "liquidation": 1800,
}


def num(v):
    try:
        f = float(v)
        if math.isfinite(f):
            return f
    except (ValueError, TypeError):
        pass
    return None


@dataclass(slots=True)
class Event:
    value: object
    ts: float
    received: float
    monotonic: float


class Market:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.last = {}
        self.errors = {}
        self.seen = OrderedDict()
        self.minute = int(clock() // 60) * 60
        self.started = clock()
        self.minutes = deque(maxlen=1500)
        self.bars = deque(maxlen=680)
        self.candles = {60: {}, 900: {}}
        self.dirty = set()
        self.book_history = deque(maxlen=65)
        self.revision = 0
        self.vol = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
        self.profile = defaultdict(float)
        self.liquidations = defaultdict(float)
        self.funding = {}
        self.wallets = {}
        self.positions = {}
        self.gaps = deque(maxlen=512)
        self.loss = set()
        self.on_close = None
        self.streams = {}
        self.last_book_ts = 0
        self.on_risk = None

    def put(self, key, value, ts=None):
        now = self.clock()
        ts = now if ts is None else ts
        if ts > now + 5 or (key in self.last and self.last[key].ts > ts):
            return False
        if (
            key.endswith((".mid", ".oracle", ".mark", ".fx", ".oi"))
            and value is not None
            and value <= 0
        ):
            value = None
        if value is None or (isinstance(value, float) and not math.isfinite(value)):
            self.fail(key, "missing")
            self.last.pop(key, None)
            return False
        self.errors.pop(key, None)
        self.last[key] = Event(value, ts, now, time.monotonic())
        if key in ("HL.mark", "HL.mid", "HL.book") and self.on_risk:
            self.on_risk()
        return True

    def fail(self, key, error):
        self.errors[key] = str(error)[:120]

    def get(self, key, ttl=None):
        e = self.last.get(key)
        if e and max(
            self.clock() - min(e.ts, e.received), time.monotonic() - e.monotonic
        ) <= (
            ttl
            if ttl is not None
            else (
                22500
                if key
                in (
                    "HL.rest.spot",
                    "HL.rest.meta",
                    "OK.instrument.rest",
                    "BY.instrument.rest",
                    "CB.products.rest",
                    "HL.UBTC",
                    "OK.contract",
                    "OK.products",
                    "BY.interval",
                )
                else 3900
                if key in ("BN.rate.rest", "BN.interval")
                else 240
                if key in ("HL.rest.1m", "HL.rest.15m", "HL.rest.funding")
                else TTL.get(key.split(".")[-1], 90)
            )
        ):
            return e.value

    def health(self):
        now = self.clock()
        return {
            k: dict(
                age=round(now - self.last[k].ts, 1) if k in self.last else None,
                valid=self.get(k) is not None,
                error=self.errors.get(k),
            )
            for k in sorted(set(self.last) | set(self.errors))
        }

    def ready(self):
        return (
            all(
                self.get("HL." + k) is not None
                for k in (
                    "mid",
                    "mark",
                    "oracle",
                    "book",
                    "15m",
                    "meta",
                    "oi",
                    "funding",
                )
            )
            and self.get("HL.trade") is not None
        )

    def fx(self):
        q = self.get("q.fx")
        u = self.get("USDT.fx")
        c = self.get("USDC.fx")
        return dict(
            q=q,
            usd=u or ((c or 1) / q if q else None),
            proxy=not (u or c),
            dislocated=any(abs(x - 1) > 0.0015 for x in (q, u, c) if x),
        )

    def premium(self):
        fx = self.fx()
        cb = self.get("CB.S.mid")
        peers = [
            p * fx["usd"]
            for m in SPOTS[:-1]
            if (p := self.get(m + ".mid")) and fx["usd"]
        ]
        if cb and len(peers) >= 2:
            return (cb / (sum(peers) / len(peers)) - 1) * 10000

    def book(self, bids, asks, ts):
        if ts < self.last_book_ts or ts > self.clock() + 5:
            return
        bids = sorted(bids, reverse=True)[:20]
        asks = sorted(asks)[:20]
        if (
            not bids
            or not asks
            or bids[0][0] >= asks[0][0]
            or any(
                not (math.isfinite(p + s) and p > 0 and s > 0)
                for p, s, *_ in bids + asks
            )
        ):
            self.put("HL.book", None, ts)
            return
        if ts == self.last_book_ts:
            return
        self.last_book_ts = ts
        self.revision += 1
        sums = [sum(x[1] for x in levels) for levels in (bids, asks)]
        if not self.book_history or int(ts) != self.book_history[-1][0]:
            self.book_history.append((int(ts), *sums))
        self.put("HL.book", (bids, asks), ts)

    def candle(self, x, interval, live=True):
        t = int(x["t"]) // 1000
        d = self.candles[interval]
        c = dict(
            time=t,
            **{k: float(x[k[0]]) for k in ("open", "high", "low", "close", "volume")},
        )
        if (
            t % interval
            or t > self.clock()
            or not all(math.isfinite(z) for z in c.values())
            or min(c["open"], c["close"]) < c["low"]
            or max(c["open"], c["close"]) > c["high"]
            or c["low"] <= 0
            or c["volume"] < 0
        ):
            return
        if live and t + interval > self.clock():
            self.put("HL." + ("1m" if interval == 60 else "15m"), t)
        if (
            t in d
            and d[t]["volume"] > c["volume"]
            and (live or t + interval > self.clock())
        ):
            return
        d[t] = c
        self.dirty.add((interval, t))
        while len(d) > (1100 if interval == 900 else 1500):
            d.pop(min(d))

    def trade(self, m, ts, ident, p, q, side, users=()):
        now = self.clock()
        p = float(p)
        q = float(q)
        if (
            side not in (-1, 1)
            or not math.isfinite(p * q)
            or min(p, q) <= 0
            or ts < self.minute
            or ts > now + 2
            or ts >= self.minute + 60
        ):
            return
        key = (m, ts if m == HL else None, str(ident))
        if key in self.seen:
            return
        self.seen[key] = 1
        if len(self.seen) > 100000:
            self.seen.popitem(last=False)
        self.put(m + ".trade", p, ts)
        fx = 1 if m in (HL, "CB.S") else self.fx()["usd"]
        v = self.vol[m]
        v[0] += p * q * side
        v[1] += p * q
        v[2] += q
        if fx:
            v[3] += p * q * fx * side
            v[4] += p * q * fx
        else:
            self.loss.add(m + ".usd")
        if m == HL:
            self.profile[round(p / 25) * 25] += q
            for i, user in enumerate(users[:2]):
                if user not in self.wallets and len(self.wallets) >= 5000:
                    continue
                hist = self.wallets.setdefault(user, deque(maxlen=49))
                slot = int(ts // 300)
                if not hist or hist[-1][0] < slot:
                    hist.append([slot, 0.0, 0.0])
                hist[-1][1 + i] += p * q

    def cohort(self):
        cutoff = int(self.clock() // 300) - 48
        ranked = []
        for u, h in list(self.wallets.items()):
            while h and h[0][0] <= cutoff:
                h.popleft()
            if not h:
                del self.wallets[u]
                self.positions.pop(u, None)
            else:
                ranked.append((sum(b + s for _, b, s in h), u))
        return [u for _, u in sorted(ranked, reverse=True)[:30]]

    def sample(self):
        users = self.cohort()
        now = self.clock()
        mark = self.get("HL.mark")
        valid = [
            self.positions[u]
            for u in users
            if u in self.positions and now - self.positions[u][-1]["time"] < 135
        ]
        pairs = [
            (h[0], h[-1])
            for h in valid
            if h[-1]["time"] - h[0]["time"] >= 40 and now - h[0]["time"] < 300
        ]
        out = dict(
            tracked=len(users),
            covered=len(valid),
            matched=len(pairs),
            age=max((int(now - h[-1]["time"]) for h in valid), default=None),
            delta=None,
            clusters={},
        )
        if len(pairs) < 5 or len(pairs) < 0.6 * len(users) or not mark:
            return out
        out["delta"] = sum(b["size"] - a["size"] for a, b in pairs)
        for pct in (1, 2, 3, 5):
            out["clusters"][str(pct)] = [
                sum(
                    abs(b["size"])
                    for a, b in pairs
                    if b["size"] * side > 0
                    and b["liq"]
                    and abs(b["liq"] / mark - 1) <= pct / 100
                )
                for side in (1, -1)
            ]
        return out

    def advance(self):
        end = int(self.clock() // 60) * 60
        if end <= self.minute:
            return
        t = self.minute
        valid = [
            m
            for m in MARKETS
            if self.started <= t
            and m not in self.loss
            and self.get(m + ".trade")
            and self.get(self.streams.get(m, "") + ".pulse")
        ]
        if end != t + 60:
            self.gaps.append((t, end, "clock"))
            valid = []
        fx = self.fx()
        row = dict(
            t=t,
            flow={
                m: [
                    *self.vol[m][:3],
                    *([None, None] if m + ".usd" in self.loss else self.vol[m][3:]),
                ]
                for m in valid
                if self.vol[m][1]
            },
            profile=dict(self.profile) if HL in valid else {},
            liq=dict(self.liquidations),
            oi={m: self.get(m + ".oi") for m in (HL, *PERPS)},
            mid=self.get("HL.mid"),
            mark=self.get("HL.mark"),
            oracle=self.get("HL.oracle"),
            premium=self.premium(),
            fx=fx,
            funding={m: self.get(m + ".funding") for m in (HL, *PERPS)},
        )
        row["oi_time"] = {
            m: self.last[m + ".oi"].ts for m in row["oi"] if row["oi"][m] is not None
        }
        row["prices"] = {
            m: self.get(m + ".mid") or self.get(m + ".mark") for m in MARKETS
        }
        row["missing"] = [m for m in MARKETS if m not in row["flow"]]
        self.minutes.append(row)
        self.vol.clear()
        self.profile.clear()
        self.liquidations.clear()
        self.loss.clear()
        self.minute = end
        bar = None
        if end % 900 == 0:
            rows = list(self.minutes)[-15:]
            if (
                len(rows) == 15
                and rows[0]["t"] == end - 900
                and rows[-1]["t"] == end - 60
            ):
                bar = {**row, "t": end - 900, "flow": {}, "profile": {}, "liq": {}}
                for m in MARKETS:
                    if all(m in r["flow"] for r in rows):
                        bar["flow"][m] = [
                            sum(col) if None not in col else None
                            for col in zip(*(r["flow"][m] for r in rows))
                        ]
                for m in ("BN.P", "BY.P"):
                    if m in bar["flow"] and self.get(m + ".pulse"):
                        bar["liq"][m] = sum(r["liq"].get(m, 0) for r in rows)
                bar["missing"] = [m for m in MARKETS if m not in bar["flow"]]
                self.bars.append(bar)
        if self.on_close:
            self.on_close(row, bar, end)
