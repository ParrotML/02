import asyncio
import csv
import io

import pytest
from conftest import Clock, T, quote, replay, signal
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.algo1.engine import evaluate
from app.algo2.execution import D
from app.config import Settings
from app.main import Runtime, create_app
from app.state.market_state import Market
from app.storage.db import DB, pack, unpack


@pytest.mark.parametrize("dev", [True, False])
def test_api(tmp_path, monkeypatch, dev):
    monkeypatch.setenv("APP_ENV", "development" if dev else "production")
    password = "test-password-for-local-only"
    monkeypatch.setenv("DASHBOARD_PASSWORD", password)
    origin = "https://testserver"
    headers = {"origin": origin}
    with TestClient(create_app(tmp_path, False), base_url=origin) as c:
        assert c.get("/healthz").json() == {"alive": True}
        if not dev:
            for path in [
                "/api/config",
                "/api/trades",
                "/api/export/equity.csv",
                "/static/app.js",
                "/readyz",
            ]:
                assert c.get(path).status_code == 401
            assert (
                c.post(
                    "/api/actions", headers=headers, json={"action": "pause"}
                ).status_code
                == 401
            )
            assert (
                c.post(
                    "/login", headers=headers, json={"password": "invalid"}
                ).status_code
                == 401
            )
            r = c.post("/login", headers=headers, json={"password": password})
            assert (
                r.is_success
                and "HttpOnly" in r.headers["set-cookie"]
                and "Secure" in r.headers["set-cookie"]
            )
        assert c.get("/readyz").status_code == 503
        assert "BTC-PERP" in c.get("/").text
        assert c.get("/api/snapshot").json()["wallet"]["equity"] == 200
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(
                "/ws/dashboard", headers={"origin": "https://other"}
            ):
                pass
        with c.websocket_connect(
            "/ws/dashboard",
            headers={
                **headers,
                "cookie": "paper_session=" + c.cookies.get("paper_session", ""),
            },
        ) as ws:
            assert not ws.receive_json()["ready"]
        cfg = c.get("/api/config").json()
        cfg["margin_cap"] = 90
        assert (
            c.post(
                "/api/config", json=cfg, headers={"origin": "https://other"}
            ).status_code
            == 403
        )
        assert c.post("/api/config", json=cfg, headers=headers).is_success
        assert (
            c.post(
                "/api/config", json={**cfg, "min_margin": 100}, headers=headers
            ).status_code
            == 422
        )
        assert (
            c.post(
                "/api/actions", headers=headers, json={"action": "reset"}
            ).status_code
            == 400
        )
        assert (
            c.post(
                "/api/actions",
                headers=headers,
                json={"action": "reset", "confirm": "RESET"},
            ).json()["wallet"]["session"]
            == 2
        )
        assert c.get("/api/export/features.csv").text.startswith("time,model,version,")
        assert c.get("/api/trades?offset=0").json() == []
        assert c.post("/logout", headers=headers, json={}).is_success
    assert '"margin_cap": 90' in (tmp_path / "config.json").read_text()


def test_production_locked(monkeypatch, tmp_path):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(RuntimeError, match="DASHBOARD_PASSWORD"):
        with TestClient(create_app(tmp_path, False)):
            pass


def test_outcomes(tmp_path):
    async def run():
        db = DB(tmp_path / "test.sqlite")
        await db.open(Market())
        try:
            conn = db.conn
            await conn.execute(
                "insert into observations values(?, 'm',NULL,100,'{}')", (T,)
            )

            def row(i):
                return (
                    900,
                    T + 900 * i,
                    pack(dict(close=101 + i, high=110 + i, low=90 - i)),
                )

            await conn.executemany(
                "insert into candles values(?,?,?)",
                [row(i) for i in range(96) if i != 12],
            )
            await db.label(T + 48 * 900 - 1)
            assert not await conn.execute_fetchall("select * from outcomes")
            await db.label(T + 48 * 900)
            assert await conn.execute_fetchall("select complete,ret from outcomes") == [
                (0, None)
            ]
            await conn.execute("insert into candles values(?,?,?)", row(12))
            await db.label(T + 96 * 900)
            rows = await conn.execute_fetchall(
                "select hours,close,high,low,complete from outcomes order by hours"
            )
            assert rows == [(12, 148, 157, 43, 1), (24, 196, 205, -5, 1)]
        finally:
            await db.conn.close()

    asyncio.run(run())


def test_end_to_end(tmp_path):
    async def run():
        clock = Clock()
        rt = Runtime(tmp_path, clock)
        await rt.start(False)
        try:
            s = rt.s
            tr = rt.trader
            assert rt.snapshot["gates"]
            replay(s)
            tr.cfg = Settings(auto_trade_enabled=True)
            for i in range(1, 97):
                candle = s.candles[900][T - i * 900]
                candle["volume"] = 1000 if i < 4 else 1
            x = evaluate(s, tr, T)
            assert x["long"]["score"] >= 65 and not x["gates"]
            rt.boundary(s.minutes[-1], s.bars[-1], T)
            assert len(tr.lots) == 1, tr.a["status"]
            p = tr.lots[0]
            q = p["q"]
            clock.t += 3600
            quote(s, 102000)
            s.funding[clock.t] = 0.0001
            tr.monitor(signal(1, 70))
            s.advance()
            assert p["partial"] and p["funding"] == -q * 102000 * D(".0001")
            await rt.db.flush(s, tr)
            state = pack(tr.a)
        finally:
            await rt.stop()
        rt = Runtime(tmp_path, clock)
        await rt.start(False)
        try:
            s = rt.s
            tr = rt.trader
            saved = unpack(state)
            assert (
                tr.a["cash"] == saved["cash"]
                and tr.lots[0]["q"] == saved["lots"][0]["q"]
            )
            tr.decide(T, signal())
            assert len(tr.lots) == 1
            clock.t += 2
            quote(s, 99000)
            tr.monitor()
            assert not tr.lots
            await rt.db.flush(s, tr)
            for name in ["features", "trades", "equity"]:
                rows = list(
                    csv.DictReader(
                        io.StringIO(
                            "".join([x async for x in rt.db.export(name, T, T + 4000)])
                        )
                    )
                )
                assert rows
                if name == "trades":
                    assert sum(D(r["amount"]) for r in rows) == tr.a["cash"]
                    assert [r["kind"] for r in rows].count("settlement") == 1
                if name == "features":
                    assert [int(r["time"]) for r in rows] == [T, T + 3600]
                    assert (
                        unpack(rows[0]["features"])["closed"]
                        and not rows[1]["reference"]
                    )
        finally:
            await rt.stop()

    asyncio.run(run())


def test_detect_ledger_mismatch(tmp_path):
    async def run():
        rt = Runtime(tmp_path, Clock())
        await rt.start(False)
        await rt.stop()
        import sqlite3

        db = sqlite3.connect(rt.db.path)
        db.execute("update ledger set amount='1'")
        db.commit()
        db.close()
        with pytest.raises(ValueError, match="ledger mismatch"):
            await DB(rt.db.path).open(Market(Clock()))

    asyncio.run(run())


def test_manual_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    clock = Clock()
    app = create_app(tmp_path, False, clock)
    headers = {"origin": "http://testserver"}
    with TestClient(app) as c:

        def enter():
            t = app.state.rt.trader
            t.cfg = Settings(auto_trade_enabled=True)
            quote(t.s)
            t.decide(clock(), signal())
            return t.lots[0]["id"]

        lot = c.portal.call(enter)
        assert (
            c.post(
                "/api/actions", json={"action": "close", "lot": lot}, headers=headers
            ).json()["wallet"]["count"]
            == 1
        )
        assert (
            c.post(
                "/api/actions", json={"action": "close_all"}, headers=headers
            ).status_code
            == 404
        )
        assert (
            c.post("/api/actions", json={"action": "pause"}, headers=headers).json()[
                "auto"
            ]
            is False
        )
        assert c.get("/api/trades").json()[0]["reason"] == "Manual"
        rows = list(csv.DictReader(io.StringIO(c.get("/api/export/trades.csv").text)))
        assert [x["kind"] for x in rows] == ["session", "entry", "trigger", "close"]
