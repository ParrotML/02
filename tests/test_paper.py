import pytest
from conftest import META, T, quote, signal

from app.algo2.execution import D, Depth
from app.algo2.risk import Reject, liquidation, maintenance, solve
from app.config import Settings


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("equity", [200, 500, 2000])
@pytest.mark.parametrize("quality", [65, 76, 90])
def test_budget(side, equity, quality):
    cfg = Settings()
    depth = Depth([[(99999, 1)], [(100001, 1)]])
    p = solve(cfg, META, depth, side, 250, quality, equity)
    assert p["risk"] <= p["budget"] <= 5 and p["margin"] <= min(100, equity / 10)
    assert p["q"] * 100000 == int(p["q"] * 100000)
    assert side * (p["entry"] - p["stop"]) <= D(".65") * side * (p["entry"] - p["liq"])
    assert p["risk"] > p["planned"] > 0


@pytest.mark.parametrize("side", [1, -1])
def test_tiers(side):
    meta = {**META, "tiers": [(0, 40), (1000, 20)]}
    assert maintenance(meta, D(1), D(1100)) == 15
    px = liquidation(meta, side, D(1050), D(1), D(100))
    assert abs(100 + side * (px - 1050) - maintenance(meta, D(1), px)) < D("1e-20")


def test_depth():
    depth = Depth([[(99, 1)], [(101, 1), (102, 1)]])
    assert depth.walk(1, D(2), 0, True) == (2, D("101.5"))
    assert depth.walk(1, D(1))[0] == 0
    assert depth.probe() is None
    with pytest.raises(Reject):
        solve(Settings(), META, depth, 1, 100, 70, 200)


@pytest.mark.parametrize("side", [1, -1])
def test_gap_stop(trader, side):
    s = trader.s
    trader.decide(T, signal(side))
    p = trader.lots[0]
    trader.decide(T, signal(side))
    assert len(trader.lots) == 1
    s.clock.t += 10
    s.put("HL.mark", 100000 - side * 5000)
    trader.monitor()
    assert p["pending"] and not p["executable"] and p["q"] == p["initial_q"]
    quote(s, 100000 - side * 5000, 0.0003)
    trader.monitor()
    assert p["q"] == p["initial_q"] - D(".0003")
    trader.monitor()
    assert p["q"] == p["initial_q"] - D(".0003")
    s.clock.t += 1
    quote(s, 100000 - side * 5000)
    trader.monitor()
    assert (
        not trader.lots
        and trader.events[-1]["cap_breach"]
        and trader.events[-1]["overrun"] > 0
    )
    assert trader.a["cash"] < 195


def test_lots(trader):
    s = trader.s
    trader.decide(T, signal())
    s.clock.t += 900
    quote(s, 101000)
    trader.decide(s.clock(), signal(-1))
    assert not len(trader.lots) > 1 and "Opposing" in trader.a["status"]
    s.clock.t += 900
    quote(s, 101000)
    trader.decide(s.clock(), signal())
    assert len(trader.lots) == 2
    assert trader.summary()["free"] == trader.a["cash"] - sum(
        p["margin"] for p in trader.lots
    )
    with pytest.raises(Reject):
        trader.reset()
    for p in trader.lots:
        trader.request(p, "Manual")
    trader.monitor()
    assert not trader.lots
    trader.reset()
    assert trader.a["session"] == 2 and trader.a["cash"] == 200


def test_funding_partial_trail(trader):
    s = trader.s
    trader.decide(T, signal())
    p = trader.lots[0]
    q = p["q"]
    s.clock.t += 3600
    quote(s, 102000)
    s.put("HL.funding", 0.0001)
    trader.monitor(signal(1, 66))
    assert p["partial"] and p["q"] < q and p["stop"] > p["entry"]
    stop = p["stop"]
    remaining = p["q"]
    s.funding[T + 3600] = 0.0002
    trader.monitor(signal(1, 66))
    trader.monitor()
    assert p["funding"] == -q * 102000 * D(".0002") and p["q"] == remaining
    assert p["stop"] >= stop
    assert trader.a["cash"] == 200 + trader.a["realized"] + p["funding"] - p["fees"]


def test_disabled_stale(trader):
    trader.s.clock.t += 200
    trader.decide(T, signal())
    assert not trader.lots and "stale" in trader.a["status"]


def test_oracle_arrives_just_after_settlement(trader):
    trader.decide(T, signal())
    p = trader.lots[0]
    s = trader.s
    s.clock.t += 3600
    s.funding[s.clock()] = 0.0001
    trader.monitor()
    assert trader.a["settlements"] and not p["funding"]
    s.clock.t += 2
    s.put("HL.oracle", 100100)
    trader.monitor()
    trader.monitor()
    assert p["funding"] == -p["q"] * 100100 * D(".0001")
    assert not trader.a["settlements"]


def test_archive_unpriced_funding(trader):
    trader.decide(T, signal())
    s = trader.s
    s.clock.t += 3700
    quote(s)
    trader.monitor()
    p = trader.lots[0]
    assert p["funding"] == 0 and trader.a["settlements"]
    trader.request(p, "Manual")
    trader.monitor()
    trader.reset()
    assert any(e["kind"] == "archive" for e in trader.events)


def test_partial_fill_liquidation_pending_once(trader):
    s = trader.s
    trader.decide(T, signal())
    s.clock.t += 9
    s.put("HL.mark", 80000)
    for _ in range(10):
        trader.monitor()
    assert len([x for x in trader.events if x["reason"] == "Liquidation"]) == 1
