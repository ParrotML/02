from .execution import D, round_price


class Reject(ValueError):
    pass


def tier(meta, value):
    previous = deduction = D(0)
    cap = 0
    for bound, maxlev in meta["tiers"]:
        if value < D(bound):
            break
        rate = D(1) / (2 * maxlev)
        deduction += D(bound) * (rate - previous)
        previous = rate
        cap = maxlev
    if not cap:
        raise Reject("Missing margin tier")
    return min(cap, meta["leverage"]), previous, deduction


def maintenance(meta, q, mark):
    _, rate, ded = tier(meta, q * mark)
    return q * mark * rate - ded


def liquidation(meta, side, entry, q, collateral):
    for bound, _ in meta["tiers"]:
        _, rate, ded = tier(meta, D(bound))
        px = max(D(0), (side * q * entry - collateral - ded) / (q * (side - rate)))
        if tier(meta, px * q)[1:] == (rate, ded):
            return px
    raise Reject("No consistent liquidation tier")


def solve(
    cfg,
    meta,
    depth,
    side,
    atr,
    quality,
    equity,
    locked=0,
    open_risk=0,
    structure=None,
    funding=0,
    exposure=0,
):
    if not meta or not depth or not atr:
        raise Reject("Missing BTC contract, depth or ATR")
    equity, locked, open_risk = map(D, (equity, locked, open_risk))
    free = equity - locked
    budget = min(
        D(cfg.min_loss)
        + D(max(0, min(35, quality - 65))) / 35 * (D(cfg.max_loss) - D(cfg.min_loss)),
        equity * D(cfg.risk_limit) - open_risk,
        free,
    )
    margin = min(
        equity * D(cfg.per_trade),
        D(cfg.margin_cap),
        free,
        equity * D(cfg.margin_limit) - locked,
    )
    if margin < D(cfg.min_margin) or budget <= 0:
        raise Reject("Margin or aggregate risk limit")
    low, high = (10, 15) if quality < 75 else (16, 25) if quality < 85 else (26, 40)
    mid = depth.mid
    spread = depth.rows[1][0][0] - depth.rows[-1][0][0]
    floor = max(mid * D(".0025"), D("2.5") * spread + mid * D(".0015"))
    distance = (
        side * (mid - D(structure))
        if structure
        else max(floor, D(atr) * D(cfg.stop_atr))
    )
    stop = round_price(mid - side * distance, meta, side)
    if stop <= 0 or side * (mid - stop) < floor - D("1e-12"):
        if structure or stop <= 0:
            raise Reject("Incompatible structural stop")
        stop = round_price(mid - side * distance, meta, -side)
    fee = D(cfg.taker)
    reserve = max(D(cfg.funding_bps) / 10000, side * D(funding) * 4)
    step = D(1).scaleb(-meta["decimals"])
    reason = "Leverage band outside contract limits"
    for lev in range(
        max(low, cfg.min_leverage), min(high, cfg.max_leverage, meta["leverage"]) + 1
    ):
        left, right = 1, int(margin * lev / mid / step) + 1
        best = None
        while left <= right:
            n = (left + right) // 2
            q = step * n
            fill, entry = depth.walk(side, q, cfg.slippage_bps)
            out, exit_px = depth.walk(-side, q, cfg.slippage_bps)
            value = q * entry
            cash = value / lev
            # Translate current exit-side depth to a book centered on the stop, then add a gap.
            normal = stop * exit_px / mid
            stress = normal - side * stop * D(cfg.gap_bps) / 10000
            planned = side * q * (entry - normal) + fee * (value + q * normal)
            loss = (
                side * q * (entry - stress)
                + fee * (value + q * stress)
                + value * reserve
            )
            if min(fill, out) < q:
                reason = "Insufficient visible depth"
            elif lev > tier(meta, value + D(exposure))[0]:
                reason = "Tier leverage limit"
            elif cash > margin or cash + value * fee > free:
                reason = "Insufficient free margin"
            elif loss > budget:
                reason = "Stress loss exceeds budget"
            else:
                liq = liquidation(meta, side, entry, q, cash - value * (fee + reserve))
                if side * (entry - stop) <= 0 or side * (entry - stop) > D(
                    cfg.liquidation_buffer
                ) * side * (entry - liq):
                    reason = "Stop too close to liquidation"
                else:
                    best = dict(
                        q=q,
                        entry=entry,
                        stop=stop,
                        liq=liq,
                        margin=cash,
                        leverage=lev,
                        notional=value,
                        entry_fee=value * fee,
                        planned=planned,
                        risk=loss,
                        budget=budget,
                        slippage=side * q * (entry - mid),
                        funding_reserve=value * reserve,
                    )
                    left = n + 1
                    continue
            right = n - 1
        if best and best["margin"] >= D(cfg.min_margin) and best["notional"] >= 10:
            return best
        if best:
            reason = "Below minimum margin or order size"
    raise Reject(reason)
