import asyncio
import fcntl
import logging
import os
import secrets
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .algo1.engine import MODEL, evaluate
from .algo2.paper_trader import Reject, Trader
from .collectors.base import Feeds
from .config import Settings, load, save
from .state.market_state import Market
from .storage.db import DB, EXPORTS, pack, public

STATIC = Path(__file__).parent / "static"


class Runtime:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.s = Market(clock)
        self.db = DB(path / "market.sqlite")
        self.snapshot = {}
        self.patterns = []
        self.changed = asyncio.Event()
        self.last_score = 0
        self.last_write = 0
        self.failed = None
        self.stopping = False

    async def start(self, online):
        self.path.mkdir(parents=True, exist_ok=True)
        self.lock = (self.path / "instance.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another process owns this data directory")
        cfg = await asyncio.to_thread(load, self.path / "config.json")
        await asyncio.to_thread(save, self.path / "config.json", cfg)
        self.trader = Trader(self.s, cfg, await self.db.open(self.s))
        last = await self.db.latest()
        self.patterns = last.get("patterns", [])
        self.s.on_close = self.boundary
        self.s.on_risk = self.risk_update
        self.feed = Feeds(self.s)
        if online:
            await self.feed.start()
        self.refresh()
        await self.db.flush(self.s, self.trader)
        self.worker = asyncio.create_task(self.loop())

    def risk_update(self):
        if self.trader.lots:
            self.trader.monitor()
        self.changed.set()

    def boundary(self, row, bar, end):
        self.db.rows.append((60, row["t"], pack(row)))
        if bar:
            self.db.rows.append((900, bar["t"], pack(bar)))
        s = self.s
        tr = self.trader
        tr.monitor()
        if end % 900 == 0:
            x = evaluate(s, tr, end, self.patterns)
            self.patterns = x["patterns"]
            candle = s.candles[900].get(end - 900)
            if (
                not bar
                or not candle
                or not s.get("HL.15m")
                or s.get("HL.15m") != end - 900
            ):
                x["gates"].append("Missing closing interval")
                s.gaps.append((end - 900, end, "HL.15m"))
            x.update(
                self.market(),
                instrument="BTC",
                closed=True,
                source="Hyperliquid perpetual",
                revision=1,
                health=s.health(),
            )
            self.db.obs.append(
                (
                    end,
                    MODEL,
                    tr.cfg.version,
                    candle["close"]
                    if candle and "Missing closing interval" not in x["gates"]
                    else None,
                    pack(x),
                )
            )
            if s.ready():
                tr.monitor(x)
            tr.decide(end, x)
            self.last_score = end
            self.snapshot = x
        a = tr.summary()
        self.db.equity.append(
            (
                end,
                a["session"],
                pack(
                    {
                        k: a[k]
                        for k in [
                            "equity",
                            "cash",
                            "locked",
                            "unrealized",
                            "realized",
                            "drawdown",
                            "risk",
                            "fees",
                            "funding",
                        ]
                    }
                ),
            )
        )
        self.changed.set()

    def market(self):
        s = self.s
        return dict(
            **{
                k: s.get("HL." + k)
                for k in (
                    "mid",
                    "mark",
                    "oracle",
                    "oi",
                    "funding",
                    "meta",
                    "premium",
                    "impact",
                )
            },
            fx=s.fx(),
            ready=s.ready(),
        )

    def refresh(self):
        s = self.s
        t = int(s.clock())
        self.last_score = s.clock()
        x = evaluate(s, self.trader, t, self.patterns)
        self.snapshot = x
        if s.ready():
            self.trader.monitor(x)

    def current(self):
        s = self.s
        tr = self.trader
        return public(
            {
                **self.snapshot,
                **self.market(),
                "now": int(s.clock()),
                "health": s.health(),
                "error": self.failed,
                "wallet": tr.summary(),
                "auto": tr.cfg.auto_trade_enabled,
                "candle": s.candles[900].get(int(s.clock() // 900) * 900),
                "chart_size": len(s.candles[900]),
                "markets": {
                    key: s.get(key)
                    for key in [
                        "BN.S.usdc",
                        "BN.P.usdc",
                        "OK.products",
                        "HL.UBTC",
                        "OK.contract",
                        "BY.interval",
                        "BN.interval",
                    ]
                },
                "bars": len(s.bars),
                "minutes": len(s.minutes),
            }
        )

    async def loop(self):
        while not self.stopping:
            try:
                self.s.advance()
                self.trader.monitor()
                now = self.s.clock()
                if now - self.last_score >= 2:
                    self.refresh()
                if self.trader.events or self.db.rows or now - self.last_write >= 10:
                    await self.db.flush(self.s, self.trader)
                    self.last_write = now
                self.changed.clear()
                try:
                    await asyncio.wait_for(self.changed.wait(), 0.5)
                except TimeoutError:
                    pass
            except Exception as exc:
                logging.exception("Supervisor paused entries")
                self.failed = type(exc).__name__
                self.trader.cfg = self.trader.cfg.model_copy(
                    update={"auto_trade_enabled": False}
                )
                await asyncio.sleep(1)

    async def stop(self):
        self.stopping = True
        self.changed.set()
        await self.feed.stop()
        await asyncio.gather(self.worker, return_exceptions=True)
        try:
            await self.db.flush(self.s, self.trader)
        finally:
            await self.db.conn.close()
            self.lock.close()


class Action(BaseModel):
    action: str
    lot: str | None = None
    confirm: str | None = None


def create_app(data=None, online=True, clock=time.time):
    sessions = {}
    attempts = deque(maxlen=20)
    control = asyncio.Lock()
    dev = os.getenv("APP_ENV") == "development"
    secret = os.getenv("DASHBOARD_PASSWORD", "")
    rt = Runtime(Path(data or os.getenv("DATA_DIR", "data")), clock)

    @asynccontextmanager
    async def lifespan(app):
        if not dev and (len(secret) < 16 or secret.startswith("replace-")):
            raise RuntimeError(
                "Production requires DASHBOARD_PASSWORD of at least 16 characters"
            )
        try:
            await rt.start(online)
        except BaseException:
            if hasattr(rt, "lock"):
                rt.lock.close()
            raise
        try:
            yield
        finally:
            await rt.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.rt = rt

    def authorized(req):
        return dev or sessions.get(req.cookies.get("paper_session"), 0) > time.time()

    def same(req):
        origin = req.headers.get("origin", "")
        host = req.headers.get("host")
        return origin == "https://" + host or dev and origin == "http://" + host

    @app.middleware("http")
    async def auth(req: Request, call_next):
        path = req.url.path
        size = req.headers.get("content-length", "0")
        if not size.isdigit() or len(size) > 8 or int(size) > 65536:
            return JSONResponse({"detail": "Request too large"}, 413)
        if req.method not in ("GET", "HEAD") and (
            not same(req)
            or req.headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            return JSONResponse({"detail": "Origin or content type rejected"}, 403)
        if path not in ("/healthz", "/login") and not authorized(req):
            return (
                RedirectResponse("/login")
                if path == "/"
                else JSONResponse({"detail": "Login required"}, 401)
            )
        res = await call_next(req)
        res.headers["Cache-Control"] = "no-store"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; object-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'"
            + (" 'unsafe-inline'" if path == "/login" else "")
        )
        res.headers["X-Content-Type-Options"] = "nosniff"
        return res

    @app.get("/login")
    def login():
        return FileResponse(STATIC / "login.html")

    @app.post("/login")
    async def enter(req: Request):
        now = time.time()
        if len(attempts) == 20 and now - attempts[0] < 60:
            raise HTTPException(429, "Try again in a minute")
        attempts.append(now)
        try:
            body = await req.json()
        except ValueError:
            raise HTTPException(400, "Invalid login request")

        if (
            not isinstance(body, dict)
            or not secret
            or not secrets.compare_digest(
                str(body.get("password", "")).encode(), secret.encode()
            )
        ):
            raise HTTPException(401, "Invalid password")
        if len(sessions) >= 32:
            sessions.pop(next(iter(sessions)))
        token = secrets.token_urlsafe(32)
        sessions[token] = now + 43200
        res = JSONResponse({"ok": True})
        res.set_cookie(
            "paper_session",
            token,
            max_age=43200,
            secure=not dev,
            httponly=True,
            samesite="strict",
        )
        return res

    @app.post("/logout")
    async def logout(req: Request):
        sessions.pop(req.cookies.get("paper_session"), None)
        return {"ok": True}

    @app.get("/")
    def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/healthz")
    async def health():
        return {"alive": True}

    @app.get("/readyz")
    async def ready():
        ok = rt.s.ready() and not rt.failed
        return JSONResponse(
            dict(initialized=True, ready=ok, health=rt.s.health(), error=rt.failed),
            200 if ok else 503,
        )

    @app.get("/api/snapshot")
    async def snapshot():
        return rt.current()

    @app.get("/api/candles")
    async def candles():
        return sorted(rt.s.candles[900].values(), key=lambda c: c["time"])

    @app.get("/api/trades")
    async def trades(
        limit: int = Query(50, ge=1, le=250), offset: int = Query(0, ge=0)
    ):
        return public(await rt.db.trades(limit, offset))

    @app.get("/api/config")
    async def config():
        return rt.trader.cfg

    async def set_config(cfg):
        if rt.failed and cfg.auto_trade_enabled:
            raise HTTPException(409, "Supervisor error")
        await asyncio.to_thread(save, rt.path / "config.json", cfg)
        rt.trader.cfg = cfg
        await rt.db.flush(rt.s, rt.trader)
        return cfg

    @app.post("/api/config")
    async def update(cfg: Settings):
        async with control:
            return await set_config(cfg)

    @app.post("/api/actions")
    async def actions(cmd: Action):
        async with control:
            tr = rt.trader
            tr.monitor()
            if cmd.action in ("pause", "reset"):
                if cmd.action == "reset" and cmd.confirm != "RESET":
                    raise HTTPException(400, "Type RESET to confirm")
                await set_config(
                    tr.cfg.model_copy(update={"auto_trade_enabled": False})
                )
                if cmd.action == "reset":
                    try:
                        tr.reset()
                    except Reject as e:
                        raise HTTPException(409, str(e))
            elif cmd.action in ("close", "close_all"):
                selected = [
                    p
                    for p in tr.lots
                    if cmd.action == "close_all" or p["id"] == cmd.lot
                ]
                if not selected:
                    raise HTTPException(404, "No matching lot")
                for p in selected:
                    tr.request(p, "Manual")
                tr.monitor()
            else:
                raise HTTPException(400, "Invalid action")
            await rt.db.flush(rt.s, tr)
            return rt.current()

    @app.get("/api/export/{name}.csv")
    async def export(name: str, start: date | None = None, end: date | None = None):
        if name not in EXPORTS:
            raise HTTPException(404)

        def stamp(d):
            return int(
                datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()
            )

        return StreamingResponse(
            rt.db.export(
                name, stamp(start) if start else 0, stamp(end) + 86399 if end else 2**50
            ),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
        )

    @app.websocket("/ws/dashboard")
    async def ws(w: WebSocket):
        if not authorized(w) or not same(w):
            return await w.close(code=1008)
        await w.accept()
        try:
            while authorized(w):
                await asyncio.wait_for(w.send_json(rt.current()), 3)
                await asyncio.sleep(2)
        except (WebSocketDisconnect, TimeoutError, RuntimeError, OSError):
            pass
        finally:
            try:
                await w.close()
            except RuntimeError:
                pass

    app.mount("/static", StaticFiles(directory=STATIC))
    return app


app = create_app()
