from app.config import Settings

from .execution import D, Depth, quantity, round_price
from .risk import Reject, liquidation, maintenance, solve


def initial(cfg, t, session=1):
    return dict(
        session=session,
        start=t,
        cash=D(cfg.initial_equity),
        base=D(cfg.initial_equity),
        lots=[],
        settlements={},
        last_entry=0,
        decision=0,
        serial=0,
        fees=D(0),
        funding=D(0),
        realized=D(0),
        wins=0,
        count=0,
        peak=D(cfg.initial_equity),
        drawdown=D(0),
        last_hour=t // 3600 * 3600,
        recent=[],
        status="Waiting for next 15m close",
    )


class Trader:
    def __init__(self, s, cfg, state=None):
        self.s = s
        self.cfg = cfg
        self.a = state or initial(cfg, int(s.clock()))
        self.events = []
        self.revision = None
        self.depth = None
        if not state:
            self.log("session", "Paper wallet opened", amount=self.a["cash"])

    @property
    def lots(self):
        return self.a["lots"]

    def log(self, kind, reason, lot=None, amount=0, **extra):
        a = self.a
        a["serial"] += 1
        event = dict(
            session=a["session"],
            seq=a["serial"],
            time=int(self.s.clock()),
            kind=kind,
            reason=reason,
            lot=lot["id"] if lot else extra.pop("lot_id", None),
            amount=D(amount),
            **extra,
        )
        self.events.append(event)
        a["recent"] = ([event] + a["recent"])[:80]

    def book(self):
        b = self.s.get("HL.book")
        if not b or not self.s.get("HL.mid"):
            return None
        if self.s.revision != self.revision:
            self.depth = Depth(b)
            self.revision = self.s.revision
        return self.depth

    def summary(self):
        a = self.a
        mark = self.s.get("HL.mark")
        locked = sum(p["margin"] for p in self.lots)
        risk = sum(p["risk"] for p in self.lots)
        upnl = (
            sum(p["side"] * p["q"] * (D(mark) - p["entry"]) for p in self.lots)
            if mark or not self.lots
            else None
        )
        equity = a["cash"] + upnl if upnl is not None else None
        if equity is not None:
            a["peak"] = max(equity, a["peak"])
            a["drawdown"] = max(a["drawdown"], (a["peak"] - equity) / a["peak"])
        return {
            **{k: v for k, v in a.items() if k != "settlements"},
            "equity": equity,
            "unrealized": upnl,
            "locked": locked,
            "free": min(equity, a["cash"]) - locked if equity is not None else None,
            "risk": risk,
            "exposure": sum(p["q"] * p["side"] for p in self.lots),
            "unsettled": len(a["settlements"]),
            "win_rate": a["wins"] / a["count"] if a["count"] else None,
        }

    def candidate(self, side, atr, quality, structure=None):
        a = self.summary()
        if a["free"] is None:
            raise Reject("Unknown exposure")
        return solve(
            self.cfg,
            self.s.get("HL.meta"),
            self.book(),
            side,
            atr,
            quality,
            min(a["equity"], a["cash"]),
            a["locked"],
            a["risk"],
            structure,
            self.s.get("HL.funding") or 0,
            abs(a["exposure"]) * D(self.s.get("HL.mark") or 0),
        )

    def decide(self, t, x):
        a = self.a
        c = self.cfg
        s = self.s
        if t <= a["decision"]:
            return
        a["decision"] = t
        try:
            if not c.auto_trade_enabled:
                raise Reject("Paper automation disabled")
            if not s.ready() or not self.book() or not 0 <= s.clock() - t <= 15:
                raise Reject("Target feed stale or decision late")
            if x["gates"]:
                raise Reject(", ".join(x["gates"]))
            if (
                s.fx()["dislocated"]
                or not s.fx()["usd"]
                or abs(s.get("HL.funding")) > c.max_hourly_funding
            ):
                raise Reject("Peg or funding guard")
            if (
                a.get("unpriced")
                or a["settlements"]
                and any(v["amount"] is None for v in a["settlements"].values())
            ):
                raise Reject("Unknown funding obligation")
            side = x["trend"]
            quality = x["long" if side == 1 else "short"]["score"]
            if not side or any(
                v is None or v < limit
                for v, limit in [
                    (side * (x["direction"]["score"] or 0), 35),
                    (x["pressure"]["score"], 50),
                    (x["persistence"]["score"], 25),
                    (quality, 65),
                ]
            ):
                raise Reject("Signal thresholds or trend alignment")
            if len(self.lots) >= c.max_lots:
                raise Reject("Lot limit")
            if any(p["side"] != side or p["pending"] for p in self.lots):
                raise Reject("Opposing lot or pending exit")
            if t - a["last_entry"] < 60 * c.cooldown_minutes:
                raise Reject("Cooldown")
            thesis = next(
                (
                    p
                    for p in x["patterns"]
                    if p["state"] == "confirmed"
                    and p["direction"] == side
                    and p["invalid"]
                    and p["age"] <= 1
                ),
                None,
            )
            plan = self.candidate(
                side, x["atr"], quality, thesis["invalid"] if thesis else None
            )
            if any(
                abs(plan["entry"] / p["entry"] - 1) < D(c.exclusion) for p in self.lots
            ):
                raise Reject("Duplicate entry zone")
            mark = s.get("HL.mark")
            if not mark or not self.book():
                raise Reject("Quote expired during sizing")
            if side * (D(mark) - plan["stop"]) <= 0:
                raise Reject("Mark through stop")
            self.book().walk(side, plan["q"], c.slippage_bps, True)
            p = dict(
                **plan,
                id=f"{a['session']}-{t}",
                time=int(s.clock()),
                side=side,
                initial_risk=plan["risk"],
                initial_stop=plan["stop"],
                initial_margin=plan["margin"],
                initial_q=plan["q"],
                fees=plan["entry_fee"],
                funding=D(0),
                gross=D(0),
                partial=False,
                pending=None,
                mfe=D(0),
                config=c.model_dump(),
                version=c.version,
                thesis=thesis["id"] if thesis else None,
                meta=s.get("HL.meta"),
                executable=None,
            )
            self.lots.append(p)
            a["cash"] -= p["fees"]
            a["fees"] += p["fees"]
            a["last_entry"] = t
            self.log(
                "entry",
                "15m signal",
                p,
                -p["fees"],
                side=side,
                price=p["entry"],
                mark=s.get("HL.mark"),
                version=c.version,
                **plan,
            )
            a["status"] = "Paper lot opened"
        except Reject as e:
            a["status"] = str(e)
            self.log("reject", str(e))

    def settle(self):
        a = self.a
        s = self.s
        hour = int(s.clock() // 3600) * 3600
        if not self.lots:
            a["last_hour"] = hour
        if hour - a["last_hour"] > 500 * 3600:
            self.log(
                "alert",
                "Missing settlement history beyond 500 hours",
                start=a["last_hour"],
                end=hour - 500 * 3600,
            )
            a["unpriced"] = True
            a["last_hour"] = hour - 500 * 3600
        for t in range(a["last_hour"] + 3600, hour + 1, 3600):
            for p in self.lots:
                if p["time"] >= t:
                    continue
                oracle = next(
                    (r["oracle"] for r in reversed(s.minutes) if r["t"] == t - 60), None
                )
                if not oracle and s.clock() - t < 10:
                    oracle = s.get("HL.oracle")
                a["settlements"][p["id"] + "/" + str(t)] = dict(
                    id=p["id"],
                    time=t,
                    qty=p["side"] * p["q"],
                    oracle=oracle,
                    estimate=s.get("HL.funding") if s.clock() - t < 60 else None,
                    amount=None,
                )
            a["last_hour"] = t
        for key, v in list(a["settlements"].items()):
            t = v["time"]
            rate = s.funding.get(t, v["estimate"])
            if t < hour - 500 * 3600:
                a["unpriced"] = True
                self.log(
                    "archive", "Unresolved hourly funding", lot_id=v["id"], obligation=v
                )
                del a["settlements"][key]
                continue
            if not v["oracle"] and 0 <= s.clock() - t < 10:
                v["oracle"] = s.get("HL.oracle")
            if rate is None or not v["oracle"]:
                continue
            amount = -v["qty"] * D(v["oracle"]) * D(rate)
            if amount != v["amount"]:
                delta = amount - (v["amount"] or 0)
                a["cash"] += delta
                a["funding"] += delta
                for p in self.lots:
                    if p["id"] == v["id"]:
                        p["funding"] += delta
                if "net" in v:
                    old = v["net"]
                    a["wins"] += int(old + delta > 0) - int(old > 0)
                    for w in a["settlements"].values():
                        if w["id"] == v["id"]:
                            w["net"] += delta
                self.log(
                    "funding",
                    "Settled rate" if t in s.funding else "Estimated rate",
                    lot_id=v["id"],
                    amount=delta,
                    settlement=t,
                    oracle=v["oracle"],
                    rate=rate,
                    qty=v["qty"],
                )
                v["amount"] = amount
            if t in s.funding:
                self.log(
                    "settlement",
                    "Historical rate reconciled",
                    lot_id=v["id"],
                    settlement=t,
                    total=amount,
                    oracle=v["oracle"],
                    rate=rate,
                )
                del a["settlements"][key]

    def request(self, p, reason, partial=False):
        if p["pending"] and (
            partial
            or p["pending"]["reason"] == reason
            or not p["pending"]["partial"]
            and reason != "Liquidation"
        ):
            return
        q = quantity(p["q"] / 2, p["meta"]) if partial else p["q"]
        if q <= 0 or partial and q * p["entry"] < 10:
            return
        p["pending"] = dict(
            reason=reason,
            partial=partial,
            remaining=q,
            trigger=self.s.get("HL.mark"),
            stop=p["stop"],
            time=int(self.s.clock()),
        )
        self.log("trigger", reason, p, trigger=p["pending"].copy())

    def fill(self, p, depth, c):
        a = self.a
        order = p["pending"]
        side = p["side"]
        q, price = depth.walk(-side, order["remaining"], c.slippage_bps, True)
        if not q:
            return
        gross = side * q * (price - p["entry"])
        fee = q * price * D(c.taker)
        fraction = q / p["q"]
        p["q"] -= q
        p["margin"] *= 1 - fraction
        p["risk"] *= 1 - fraction
        p["gross"] += gross
        p["fees"] += fee
        a["cash"] += gross - fee
        a["fees"] += fee
        a["realized"] += gross
        order["remaining"] -= q
        net = p["gross"] - p["fees"] + p["funding"]
        if not order["remaining"]:
            if order["partial"]:
                p["partial"] = True
            p["pending"] = None
        if not p["q"]:
            self.lots.remove(p)
            a["count"] += 1
            a["wins"] += int(net > 0)
            for w in a["settlements"].values():
                if w["id"] == p["id"]:
                    w["net"] = net
        self.log(
            "close" if not p["q"] else "partial",
            order["reason"],
            p,
            gross - fee,
            q=q,
            price=price,
            fee=fee,
            gross=gross,
            net=net,
            funding=p["funding"],
            fees=p["fees"],
            trigger=order.copy(),
            mark=self.s.get("HL.mark"),
            initial_risk=p["initial_risk"],
            allocated_fees=p["entry_fee"] * q / p["initial_q"] + fee,
            allocated_funding=(p["funding"] - p.get("allocated_funding", 0)) * fraction,
            overrun=max(0, -net - p["initial_risk"]),
            cap_breach=-net > D(c.max_loss),
            return_on_margin=net / p["initial_margin"],
            initial_margin=p["initial_margin"],
            side=side,
            version=p["version"],
        )

        p["allocated_funding"] = (
            p.get("allocated_funding", 0)
            + (p["funding"] - p.get("allocated_funding", 0)) * fraction
        )

    def monitor(self, x=None):
        self.settle()
        s = self.s
        depth = self.book()
        mark = s.get("HL.mark")
        for p in self.lots.copy():
            c = Settings.model_validate(p["config"])
            side = p["side"]
            q = p["q"]
            meta = s.get("HL.meta") or p["meta"]
            collateral = (
                p["margin"]
                + p["funding"]
                - p.get("allocated_funding", 0)
                - p["entry_fee"] * q / p["initial_q"]
            )
            p["liq"] = liquidation(meta, side, p["entry"], q, collateral)
            if mark:
                if collateral + side * q * (D(mark) - p["entry"]) <= maintenance(
                    meta, q, D(mark)
                ):
                    self.request(p, "Liquidation")
                elif side * (D(mark) - p["stop"]) <= 0:
                    self.request(p, "Stop")
            p["executable"] = None
            uncertain = not depth or not mark or not s.get("HL.meta")
            if uncertain != p.get("uncertain", False):
                self.log(
                    "alert",
                    "Market data unavailable"
                    if uncertain
                    else "Risk monitoring restored",
                    p,
                )
            p["uncertain"] = uncertain
            if depth:
                filled, px = depth.walk(-side, q, c.slippage_bps)
                if filled == q:
                    p["executable"] = (
                        p["gross"]
                        + p["funding"]
                        - p["fees"]
                        + q * (side * (px - p["entry"]) - px * D(c.taker))
                    )
            if x:
                urgency = x["exit_long" if side > 0 else "exit_short"]["score"]
                if urgency is not None and urgency >= 80:
                    self.request(p, "Exit urgency")
                elif (
                    side * (x["direction"]["score"] or 0) <= -35
                    and x["trend"] == -side
                    and (x["persistence"]["score"] or 0) > 35
                ):
                    self.request(p, "Opposite trend")
                elif p["thesis"] and any(
                    z["id"] == p["thesis"] and z["state"] == "invalidated"
                    for z in x["patterns"]
                ):
                    self.request(p, "Pattern invalidated")
                elif (
                    urgency is not None
                    and 60 <= urgency < 80
                    and not p["partial"]
                    and (p["executable"] or 0) > p["margin"] * D(".005")
                ):
                    self.request(p, "Signal reduction", True)
            if p["pending"]:
                if depth:
                    self.fill(p, depth, c)
                if not p["q"] or p["pending"]:
                    continue
                q = p["q"]
                filled, px = depth.walk(-side, q, c.slippage_bps)
                p["executable"] = (
                    None
                    if filled < q
                    else p["gross"]
                    + p["funding"]
                    - p["fees"]
                    + q * (side * (px - p["entry"]) - px * D(c.taker))
                )
            if p["executable"] is None or not mark:
                continue
            p["mfe"] = max(p["mfe"], p["executable"])
            r = p["mfe"] / p["initial_risk"]
            stop = p["stop"]
            if p["partial"] or c.breakeven and r >= D(c.breakeven_r):
                be = (
                    (side * p["entry"] + (p["fees"] - p["funding"] - p["gross"]) / q)
                    / (side - D(c.taker))
                    * depth.mid
                    / px
                )
                if side * (be - stop) > 0:
                    stop = be
            if c.trailing and r >= D(c.trailing_r) and x and x["atr"]:
                trail = px - side * D(x["atr"]) * D(c.trail_atr)
                if side * (trail - stop) > 0:
                    stop = trail
            stop = round_price(stop, meta, side)
            if (
                side * (stop - p["stop"]) > 0
                and min(side * (px - stop), side * (D(mark) - stop)) > 0
            ):
                p["stop"] = stop

    def reset(self):
        if self.lots:
            raise Reject("Close all lots before reset")
        for v in self.a["settlements"].values():
            self.log(
                "archive",
                "Unresolved funding archived without further cash adjustment",
                lot_id=v["id"],
                obligation=v,
            )
        self.log("reset", "Session archived")
        self.a = initial(self.cfg, int(self.s.clock()), self.a["session"] + 1)
        self.log("session", "Paper wallet reset", amount=self.a["cash"])
