import math

from app.algo2.execution import Depth
from app.algo2.risk import Reject
from app.state.market_state import PERPS, SPOTS

from .features import (
    atr,
    avg,
    chart,
    flow_score,
    flows,
    momentum,
    oi,
    profile,
    vwap,
    windows,
)
from .normalizer import group, rank, sign, signed
from .patterns import detect

MODEL = "btc-15m.1"


def evaluate(s, trader, t, previous=()):
    end = t // 900 * 900
    cfg = trader.cfg
    weights = cfg.weights
    c = chart(s, end)
    b = [x for x in s.bars if x["t"] < end][-673:]
    if b and b[-1]["t"] != end - 900:
        b = []
    scale = atr(c)
    px = c[-1]["close"] if c else None
    trend = sign(px - c[-17]["close"]) if len(c) > 16 else 0
    wallet = s.sample()
    fx = s.fx()
    book = s.get("HL.book")
    mid = s.get("HL.mid")
    mark = s.get("HL.mark")
    oracle = s.get("HL.oracle")
    rate = s.get("HL.funding")

    def assess(k, items):
        return group(k, weights, t, items)

    f1, f4, f12, f24 = [flows(b, n) for n in (4, 16, 48, 96)]
    d4, d12, d24 = [oi(b, n) for n in (16, 48, 96)]
    history = [x["premium"] for x in b[:-1]]
    premium = s.premium()
    prem = None
    if (
        premium is not None
        and len(b) > 16
        and b[-17]["t"] == end - 17 * 900
        and b[-5]["premium"] is not None
        and b[-17]["premium"] is not None
    ):
        prem = signed(
            0.5 * premium
            + 0.3 * (premium - b[-5]["premium"])
            + 0.2 * (premium - b[-17]["premium"]),
            history,
        )
    long, short = wallet["clusters"].get("3", (0, 0))
    whale = (
        75 * math.tanh(wallet["delta"] / 3) + 25 * (short - long) / max(long + short, 1)
        if wallet["delta"] is not None
        else None
    )

    def context(a, z, change, other, periods, label):
        f = (
            avg([flow_score(a), flow_score(z)])
            if None not in (flow_score(a), flow_score(z))
            else None
        )
        mom = momentum(c, scale, periods)
        matrix = None
        if None not in (change, other, mom, f):
            delta = (change + other) / 2
            matrix = (
                (0.6 * mom + 0.4 * f) * (0.35 + 0.65 * math.tanh(max(0, delta) * 80))
                if delta >= 0
                else 0.15 * mom
            )
        return assess(
            "direction",
            dict(
                flow=(
                    [a, z],
                    "signed share",
                    f,
                    label,
                    "Equal venue caps, spot 50%, external perp 30%, HL 20%",
                    min(len(a), len(z)) / 8,
                ),
                momentum=(
                    {
                        str(n): math.log(px / c[-1 - n]["close"])
                        for n in periods
                        if len(c) > n
                    },
                    "log return",
                    mom,
                    "15m bars",
                    "Signed returns scaled by ATR and square root of time",
                ),
                premium=(
                    premium,
                    "bps",
                    prem,
                    "1h / 4h",
                    "Coinbase minus converted spot, level and changes",
                    0.75 if fx["proxy"] else 1,
                ),
                expansion=(
                    [change, other],
                    "BTC OI change ratio",
                    matrix,
                    label,
                    "Expansion supports aligned flow, unwinds weaken it",
                ),
                wallets=(
                    wallet,
                    "BTC",
                    whale,
                    "matched polls",
                    "Sample net change and reported liquidation skew",
                    wallet["matched"] / max(1, wallet["tracked"]),
                ),
            ),
        )

    q1 = context(f4, f12, d4, d12, {4: 0.15, 16: 0.35, 48: 0.3, 96: 0.2}, "4h / 12h")
    day = context(f12, f24, d12, d24, {48: 0.45, 96: 0.55}, "12h / 24h")

    def orientation(g):
        v = g["score"]
        return (
            sign(v) if v and abs(v) > 30 and g["coverage"] >= 100 * cfg.coverage else 0
        )

    direction = orientation(q1)
    bias = direction if direction == orientation(day) else 0
    probe = Depth(book).probe() if book else None
    impact = None
    if probe and direction:
        impact = 50 + 50 * direction * (probe["sell_bps"] - probe["buy_bps"]) / max(
            0.001, probe["sell_bps"] + probe["buy_bps"]
        )
    recent = avg(list(f1.values()))
    hist = []
    for i in range(3, len(b) - 1):
        rows = b[i - 3 : i + 1]
        if rows[-1]["t"] - rows[0]["t"] == 2700:
            hist.append((rows[-1]["t"], avg(flows(rows, 4).values())))
    session = [
        v for at, v in hist if at // 28800 % 3 == t // 28800 % 3 and v is not None
    ]
    baseline = session if len(session) >= 20 else [v for _, v in hist]
    aggression = signed(recent, baseline)
    venue = {"HL": 2, "BN": 3, "OK": 2, "BY": 2, "CB": 1}
    votes = {m: avg([v for k, v in f1.items() if k.split(".")[0] == m]) for m in venue}
    available = sum(venue[k] for k, v in votes.items() if v is not None)
    breadth = (
        100
        * sum(venue[k] for k, v in votes.items() if v is not None and v * direction > 0)
        / available
        if direction and available
        else None
    )
    persistence = None
    if (
        direction
        and len(b) >= 6
        and flows(b, 6).get("HL") is not None
        and all(b[i][k] for i in (-6, -1) for k in ("mid", "mark", "oracle"))
    ):
        persistence = (
            100
            * (
                sum(x["flow"]["HL"][0] * direction > 0 for x in b[-6:])
                + sum(
                    direction * (b[-1][k] - b[-6][k]) > 0
                    for k in ("mid", "mark", "oracle")
                )
            )
            / 9
        )
    q2 = assess(
        "pressure",
        dict(
            aggression=(
                recent,
                "signed share",
                max(0, direction * aggression)
                if direction and aggression is not None
                else None,
                "1h",
                "Flow aligned to Q1, UTC session baseline when available",
            ),
            impact=(
                probe,
                "USD / bps",
                impact,
                "current",
                "Largest symmetric executable probe, up to $2M",
            ),
            breadth=(
                votes,
                "signed share",
                breadth,
                "1h",
                "Weighted venue agreement",
                available / 10,
            ),
            persistence=(
                persistence,
                "score",
                persistence,
                "6 bars",
                "HL flow and mid, mark, oracle alignment",
            ),
        ),
    )
    spot = avg([f1.get(m) for m in SPOTS])
    local = f1.get("HL")
    matrix = q1["features"][3]["score"]
    harmony = (
        trend
        * 100
        * math.tanh(5 * (spot + local) / 2)
        * (1 if spot * local >= 0 else 0.25)
        if trend and None not in (spot, local)
        else None
    )
    prev = (
        flows(b[:-4], 4).get("HL") if len(b) >= 8 and b[-8]["t"] == end - 7200 else None
    )
    efficiency = (
        abs(px - c[-5]["close"])
        / max(0.01, sum(abs(x["close"] - y["close"]) for x, y in zip(c[-4:], c[-5:-1])))
        if scale
        else None
    )
    absorption = exhaustion = quality = None
    if trend and None not in (local, prev, efficiency):
        absorption = math.tanh(6 * local) * (1 - efficiency)
        exhaustion = (
            max(0, trend * (prev - local))
            if trend * px >= max(trend * z["close"] for z in c[-16:])
            else 0
        )
        quality = 100 * (
            trend * sign(px - c[-5]["close"]) * efficiency
            - trend * absorption
            - exhaustion
        )

    def liquid(r):
        return sum(abs(z) for z in r["liq"].values()) if r["liq"] else None

    climax = rank(liquid(b[-1]), [liquid(r) for r in b[:-1]]) if b else None
    velocity = crowding = None
    if (
        len(b) >= 5
        and trend
        and climax is not None
        and rate is not None
        and b[-5]["funding"].get("HL") is not None
        and b[-5]["mark"]
        and b[-5]["oracle"]
        and mark
        and oracle
    ):
        velocity = (rate - b[-5]["funding"]["HL"]) * 10000 + (
            mark / oracle - b[-5]["mark"] / b[-5]["oracle"]
        ) * 1000
        crowding = -50 * math.tanh(trend * velocity) - max(0, climax - 75) * 2 * (
            1 - efficiency
        )
    q3 = assess(
        "persistence",
        dict(
            positions=(
                [matrix, whale],
                "scores",
                trend * avg([matrix, whale]) if trend and matrix is not None else None,
                "4h / 12h",
                "Expansion plus matched sample relative to 4h trend",
                1 if whale is not None else 0.8,
            ),
            harmony=(
                [local, spot],
                "signed share",
                harmony,
                "1h",
                "Perp vs spot, conflict discounted",
            ),
            efficiency=(
                [efficiency, absorption, exhaustion],
                "ratio",
                quality,
                "1h / 2h",
                "Path efficiency less signed absorption and exhaustion",
            ),
            crowding=(
                [velocity, climax],
                "scaled change / rank",
                crowding,
                "1h",
                "Funding and basis velocity, reported liquidation stall",
            ),
        ),
    )
    pats = detect(c, b, wallet, scale, previous)
    vp = profile(s, end)
    vw = vwap(c[-96:]) if len(c) >= 96 else None
    out = dict(
        time=t,
        model=MODEL,
        config=cfg.version,
        direction=q1,
        day=day,
        bias=bias,
        trend=trend,
        pressure=q2,
        persistence=q3,
        patterns=pats,
        atr=scale,
        vwap=vw,
        week=momentum(c, scale, {672: 1}),
        minimum=cfg.coverage * 100,
        gates=[],
    )
    micro = (
        s.minutes[-1]["flow"].get("HL")
        if s.minutes and s.minutes[-1]["t"] == t // 60 * 60 - 60
        else None
    )
    for side, key in [(1, "long"), (-1, "short")]:
        plan = None
        cost = None
        reason = "Pre-size at 70, final sizing uses entry score"
        if mid and scale and rate is not None and book:
            try:
                p = trader.candidate(side, scale, 70)
                plan = {k: float(v) for k, v in p.items()}
                friction = (
                    plan["entry_fee"] * 2
                    + plan["slippage"] * 2
                    + max(0, side * rate) * 4 * plan["notional"]
                )
                cost = (
                    100
                    - 120 * friction / plan["risk"]
                    - 25
                    * abs(
                        (plan["entry"] - plan["stop"]) / (plan["entry"] - plan["liq"])
                    )
                )
            except Reject as exc:
                reason = str(exc)
        value = (
            100
            - 30 * max(0, side * (mid - vw) / scale)
            - 20 * abs(mid - vp["poc"]) / scale
            if vp and vw and mid and scale
            else None
        )
        basis = (
            10000 * side * (mid / ((oracle + mark) / 2) - 1)
            if mid and oracle and mark
            else None
        )
        chase = (
            100 - 5 * max(0, basis) - min(100, abs(fx["q"] - 1) * 20000)
            if basis is not None and fx["q"]
            else None
        )
        bar = flows(b, 1).get("HL")
        execution = replenish = None
        if (
            micro
            and bar is not None
            and plan
            and len(s.book_history) >= 10
            and t - s.book_history[-10][0] <= 20
        ):
            k = 1 if side > 0 else 2
            h = s.book_history
            replenish = h[-1][k] / h[-10][k] - 1
            execution = (
                65
                + 25 * math.tanh(4 * side * (micro[0] / micro[1] + bar))
                + 10 * math.tanh(replenish)
                - 10000 * plan["slippage"] / plan["notional"]
            )
        out[key] = assess(
            "entry",
            dict(
                value=(
                    [vw, vp],
                    "USD",
                    value,
                    "24h",
                    "Rolling VWAP and trade profile, $25 bins",
                ),
                basis=(
                    [basis, fx["q"]],
                    "bps / ratio",
                    chase,
                    "now",
                    "Adverse premium to mark and oracle plus peg deviation",
                ),
                execution=(
                    [micro, bar, replenish],
                    "flow / ratio",
                    execution,
                    "1m / 15m",
                    "Taker confirmation, depth change and estimated slippage",
                ),
                risk=(plan, "USD", cost, "4h reserve", reason),
            ),
        )
        divergence = (
            50
            + 50 * math.tanh(side * (prev - local) * 6)
            - 20 * side * sign(px - c[-5]["close"])
            if prev is not None and local is not None and scale
            else None
        )
        abandonment = (
            50 - 40 * math.tanh(side * spot * 7) - 30 * math.tanh(d4 * 100)
            if None not in (spot, d4)
            else None
        )
        opposition = (
            50
            + 20 * side * math.tanh((probe["buy_bps"] - probe["sell_bps"]))
            + 20 * side * absorption
            - 20 * side * math.tanh(wallet["delta"])
            if probe and absorption is not None and whale is not None
            else None
        )
        stretch = (
            20 * max(0, side * (px - vw) / scale)
            + 25 * max(0, math.tanh(rate * 10000 * side))
            + max(0, climax - 75)
            if vw and scale and rate is not None and climax is not None
            else None
        )
        out["exit_" + key] = assess(
            "exit",
            dict(
                divergence=(
                    [prev, local],
                    "signed share",
                    divergence,
                    "2h",
                    "Deceleration against price progress",
                ),
                abandonment=(
                    [spot, d4],
                    "ratio",
                    abandonment,
                    "1h / 4h",
                    "Spot withdrawal and OI decline",
                ),
                opposition=(
                    [probe, absorption, wallet["delta"]],
                    "bps / share / BTC",
                    opposition,
                    "live / 1h",
                    "Visible resistance, absorption and sample reduction",
                ),
                stretch=(
                    [vw, rate, climax],
                    "USD / hourly / rank",
                    stretch,
                    "24h",
                    "VWAP stretch, adverse funding and liquidation climax",
                ),
            ),
        )
    for label, markets, minimum in [
        ("spot", SPOTS, cfg.min_spot),
        ("perp", PERPS, cfg.min_perp),
    ]:
        if (
            sum(bool(s.get(m + ".trade")) and m in f12 and m in f24 for m in markets)
            < minimum
        ):
            out["gates"].append(label + " coverage")
    if not s.ready():
        out["gates"].append("Target unavailable")
    if not vp or "HL" not in f24 or not scale or "HL" not in f12 or not micro or not vw:
        out["gates"].append("Incomplete windows")
    if any(
        g["coverage"] < cfg.coverage * 100 or g["score"] is None
        for g in [q1, q2, q3, out["long" if trend > 0 else "short"]]
    ):
        out["gates"].append("Insufficient evidence")
    if fx["dislocated"] or not fx["usd"]:
        out["gates"].append("FX protection")
    if rate is not None and abs(rate) > cfg.max_hourly_funding:
        out["gates"].append("Funding limit")
    if bias != trend or not bias:
        out["gates"].append("No aligned bias")
    for key in ("direction", "day"):
        g = out[key]
        g["label"] = (
            "Warming up"
            if g["coverage"] < out["minimum"] or g["score"] is None
            else {1: "Bullish", -1: "Bearish", 0: "No edge"}[orientation(g)]
        )
    q3["label"] = (
        "Warming up"
        if q3["score"] is None or q3["coverage"] < out["minimum"]
        else "Continuation"
        if q3["score"] > 35
        else "Reversal risk"
        if q3["score"] < -35
        else "Range or pullback"
    )
    out["windows"] = windows(c, b)
    return out
