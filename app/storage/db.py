import asyncio
import csv
import io
import json
from decimal import Decimal

import aiosqlite


def pack(value):
    return json.dumps(
        value,
        default=lambda x: {"$decimal": str(x)},
        allow_nan=False,
        separators=(",", ":"),
    )


def unpack(value):
    return json.loads(
        value, object_hook=lambda d: Decimal(d["$decimal"]) if "$decimal" in d else d
    )


def public(value):
    return json.loads(json.dumps(value, default=float, allow_nan=False))


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS config(version TEXT PRIMARY KEY,body TEXT);
CREATE TABLE IF NOT EXISTS checkpoint(id INTEGER PRIMARY KEY,body TEXT);
CREATE TABLE IF NOT EXISTS candles(period INTEGER,t INTEGER,body TEXT,PRIMARY KEY(period,t));
CREATE TABLE IF NOT EXISTS aggregates(period INTEGER,t INTEGER,body TEXT,PRIMARY KEY(period,t));
CREATE TABLE IF NOT EXISTS observations(t INTEGER PRIMARY KEY,model TEXT,version TEXT REFERENCES config,reference REAL,body TEXT);
CREATE TABLE IF NOT EXISTS outcomes(t INTEGER REFERENCES observations,hours INTEGER,reference REAL,close REAL,high REAL,low REAL,ret REAL,mfe REAL,mae REAL,complete INTEGER,labeled INTEGER,PRIMARY KEY(t,hours));
CREATE TABLE IF NOT EXISTS ledger(session INTEGER,seq INTEGER,time INTEGER,kind TEXT,lot TEXT,amount TEXT,body TEXT,PRIMARY KEY(session,seq));
CREATE INDEX IF NOT EXISTS ledger_time ON ledger(time);
CREATE TABLE IF NOT EXISTS settlements(lot TEXT,t INTEGER,body TEXT,PRIMARY KEY(lot,t));
CREATE TABLE IF NOT EXISTS equity(t INTEGER,session INTEGER,body TEXT,PRIMARY KEY(t,session));
CREATE TABLE IF NOT EXISTS gaps(start REAL,end REAL,source TEXT,PRIMARY KEY(start,end,source));
PRAGMA user_version=1;
"""
EXPORTS = {
    "features": """SELECT o.t AS time,o.model,o.version,o.reference,o.body AS features,
 a.ret AS return12,a.mfe AS mfe12,a.mae AS mae12,a.complete AS complete12,
 b.ret AS return24,b.mfe AS mfe24,b.mae AS mae24,b.complete AS complete24
 FROM observations o LEFT JOIN outcomes a ON a.t=o.t AND a.hours=12 LEFT JOIN outcomes b ON b.t=o.t AND b.hours=24 WHERE o.t BETWEEN ? AND ? ORDER BY o.t""",
    "trades": "SELECT time,session,seq,kind,lot,amount,body FROM ledger WHERE time BETWEEN ? AND ? AND kind NOT IN ('reject','alert') ORDER BY time,session,seq",
    "equity": "SELECT t AS time,session,body FROM equity WHERE t BETWEEN ? AND ? ORDER BY t",
}


class DB:
    def __init__(self, path):
        self.path = path
        self.lock = asyncio.Lock()
        self.rows = []
        self.obs = []
        self.configs = {}
        self.equity = []
        self.last_label = 0
        self.last_trim = 0

    async def open(self, s):
        self.conn = await aiosqlite.connect(self.path)
        try:
            return await self.restore(s)
        except BaseException:
            await self.conn.close()
            raise

    async def restore(self, s):
        if (await self.conn.execute_fetchall("pragma user_version"))[0][0] > 1:
            raise RuntimeError("Newer database schema")
        await self.conn.executescript(SCHEMA)
        for table, k, n in [
            ("candles", 900, 1000),
            ("candles", 60, 300),
            ("aggregates", 60, 1500),
            ("aggregates", 900, 680),
        ]:
            rows = await self.conn.execute_fetchall(
                f"SELECT t,body FROM {table} WHERE period=? ORDER BY t DESC LIMIT ?",
                (k, n),
            )
            for t, data in reversed(rows):
                if table == "candles":
                    s.candles[k][t] = unpack(data)
                elif t + k <= s.clock():
                    (s.minutes if k == 60 else s.bars).append(unpack(data))
        if s.minutes and s.minutes[-1]["t"] + 60 < s.minute:
            s.gaps.append((s.minutes[-1]["t"] + 60, s.minute, "offline"))
        rows = await self.conn.execute_fetchall("select body from checkpoint")
        if rows:
            a = unpack(rows[0][0])
            if abs(
                a["base"] + a["realized"] + a["funding"] - a["fees"] - a["cash"]
            ) > Decimal("1e-15"):
                raise ValueError("Wallet reconciliation failed")
            balance = Decimal(0)
            seq = 0
            async with self.conn.execute(
                "select seq,amount from ledger where session=? order by seq",
                (a["session"],),
            ) as cur:
                async for number, amount in cur:
                    seq += 1
                    if number != seq:
                        raise ValueError("Cash event missing")
                    balance += Decimal(amount)
            if seq != a["serial"] or abs(balance - a["cash"]) > Decimal("1e-15"):
                raise ValueError("Cash ledger mismatch")
            return a
        if await self.conn.execute_fetchall("select 1 from ledger limit 1"):
            raise ValueError("Missing wallet checkpoint")

    async def latest(self):
        rows = await self.conn.execute_fetchall(
            "select body from observations order by t desc limit 1"
        )
        return unpack(rows[0][0]) if rows else {}

    async def flush(self, s, trader):
        async with self.lock:
            conn = self.conn
            now = int(s.clock())
            a = trader.a
            cfg = trader.cfg
            self.configs[cfg.version] = cfg.model_dump_json()
            events = trader.events
            trader.events = []
            dirty = s.dirty
            s.dirty = set()
            candles = [
                (k, t, pack(s.candles[k][t])) for k, t in dirty if t in s.candles[k]
            ]
            gaps = list(s.gaps)
            s.gaps.clear()
            aggregates, self.rows = self.rows, []
            obs, self.obs = self.obs, []
            equity, self.equity = self.equity, []
            checkpoint = pack(a)
            ledger = [
                (
                    r["session"],
                    r["seq"],
                    r["time"],
                    r["kind"],
                    r["lot"],
                    str(r["amount"]),
                    pack(r),
                )
                for r in events
            ]
            settled = [
                (r["lot"], r["settlement"], pack(r))
                for r in events
                if r["kind"] == "settlement"
            ]
            try:
                await conn.execute("BEGIN IMMEDIATE")
                await conn.executemany(
                    "insert or ignore into config values(?,?)",
                    list(self.configs.items()),
                )
                await conn.executemany(
                    "insert or replace into candles values(?,?,?)", candles
                )
                await conn.executemany(
                    "insert or ignore into aggregates values(?,?,?)", aggregates
                )
                await conn.executemany(
                    "insert or ignore into observations values(?,?,?,?,?)", obs
                )
                await conn.executemany(
                    "insert into ledger values(?,?,?,?,?,?,?)", ledger
                )
                await conn.executemany("insert into settlements values(?,?,?)", settled)
                await conn.executemany(
                    "insert or replace into equity values(?,?,?)", equity
                )
                await conn.executemany("insert or ignore into gaps values(?,?,?)", gaps)
                await conn.execute(
                    "insert or replace into checkpoint values(1,?)", (checkpoint,)
                )
                if now - self.last_label >= 60:
                    await self.label(now)
                    self.last_label = now
                if now - self.last_trim >= 3600:
                    for table in ["candles", "aggregates"]:
                        for period, days in [(60, 2), (900, 10)]:
                            await conn.execute(
                                f"delete from {table} where period=? and t<?",
                                (period, now - days * 86400),
                            )
                    self.last_trim = now
                await conn.commit()
                self.configs.clear()
            except BaseException:
                await conn.rollback()
                trader.events = events + trader.events
                s.dirty.update(dirty)
                s.gaps.extend(gaps)
                self.rows[:0] = aggregates
                self.obs[:0] = obs
                self.equity[:0] = equity
                raise

    async def label(self, now):
        for h in (12, 24):
            n = h * 4
            pending = await self.conn.execute_fetchall(
                """SELECT o.t,o.reference FROM observations o LEFT JOIN outcomes l ON l.t=o.t AND l.hours=?
    WHERE o.t<=? AND o.reference>0 AND (l.t IS NULL OR (l.complete=0 AND o.t>?)) ORDER BY o.t DESC LIMIT 256""",
                (h, now - h * 3600, now - 9 * 86400),
            )
            for t, ref in pending:
                rows = await self.conn.execute_fetchall(
                    "select t,body from candles where period=900 and t>=? and t<? order by t",
                    (t, t + n * 900),
                )
                data = [unpack(v) for _, v in rows]
                values = [None] * 6
                ok = len(rows) == n and all(
                    a == t + 900 * i for i, (a, _) in enumerate(rows)
                )
                if ok:
                    px = data[-1]["close"]
                    hi = max(d["high"] for d in data)
                    lo = min(d["low"] for d in data)
                    values = [px, hi, lo, px / ref - 1, hi / ref - 1, lo / ref - 1]
                await self.conn.execute(
                    "insert or replace into outcomes values(?,?,?,?,?,?,?,?,?,?,?)",
                    (t, h, ref, *values, int(ok), now),
                )

    async def trades(self, limit, offset):
        rows = await self.conn.execute_fetchall(
            "select body from ledger where kind in ('entry','partial','close','funding','settlement') order by session desc,seq desc limit ? offset ?",
            (limit, offset),
        )
        return [unpack(x[0]) for x in rows]

    async def export(self, name, start, end):
        async with aiosqlite.connect(self.path) as reader:
            async with reader.execute(EXPORTS[name], (start, end)) as cur:
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow([d[0] for d in cur.description])
                async for row in cur:
                    writer.writerow([safe(v) for v in row])
                    if buf.tell() > 32768:
                        yield buf.getvalue()
                        buf.seek(0)
                        buf.truncate()
                yield buf.getvalue()


def safe(v):
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
        try:
            Decimal(v)
        except Exception:
            return "'" + v
    return v
