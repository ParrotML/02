import pytest
from conftest import T, replay

from app.algo1.engine import evaluate
from app.algo1.normalizer import group, rank, signed
from app.algo1.patterns import detect
from app.config import Settings


def test_normalize():
    assert rank(2, [1] * 19) is None and rank(2, [1] * 20) == 100
    assert rank(2, [2] * 20) == 50 and signed(0, [0] * 50) == 0
    assert signed(2, [3] * 20) > 0 and signed(-2, [3] * 20) < 0
    g = group(
        "direction",
        Settings().weights,
        0,
        dict(flow=(1, "", 12, "", ""), momentum=(None, "", None, "", "")),
    )
    assert (
        g["coverage"] == 30
        and g["score"] == 12
        and g["features"][0]["effective"] == 100
    )


def test_warmup(trader):
    x = evaluate(trader.s, trader, T)
    assert x["direction"]["score"] is None and x["gates"]
    trader.decide(T, x)
    assert not trader.lots


@pytest.mark.parametrize("d", [1, -1, 0])
def test_causal_engine(trader, d):
    s = trader.s
    replay(s, d)
    x = evaluate(s, trader, T)
    print(
        {
            k: x[k]["score"]
            for k in ["direction", "pressure", "persistence", "long", "short"]
        },
        x["gates"],
    )
    assert x["trend"] == d
    if d:
        assert (
            x["direction"]["score"] * d >= 35
            and x["pressure"]["score"] >= 50
            and x["persistence"]["score"] > 25
            and x["bias"] == d
        )
        assert not x["gates"]
    else:
        assert x["pressure"]["score"] is None and x["gates"]
    s.candles[900][T] = {"time": T, "close": 1}
    assert x == evaluate(s, trader, T)
    for k in (
        "direction",
        "pressure",
        "persistence",
        "long",
        "short",
        "exit_long",
        "exit_short",
    ):
        assert x[k]["score"] is None or abs(x[k]["score"]) <= 100


def test_sweep_invalidation(trader):
    s = trader.s
    replay(s, 0)
    c = list(s.candles[900].values())[-60:]
    c[-1].update(low=99500)
    pats = detect(c, [], s.sample(), 100)
    assert any(p["name"] == "Sweep 16" and p["state"] == "confirmed" for p in pats)
    c.append(dict(time=T, low=99000, high=100000, open=99999, close=99000, volume=1))
    assert any(
        p["state"] == "invalidated" for p in detect(c, [], s.sample(), 100, pats)
    )


def test_confirmed_compression_carries_range(trader):
    s = trader.s
    replay(s, 0)
    c = list(s.candles[900].values())[-60:]
    p = dict(
        name="Compression",
        state="confirmed",
        level=[98000, 99000],
        invalid=98000,
        direction=1,
        id="break",
        time=T - 1800,
    )
    assert any(x["id"] == "break" for x in detect(c, [], s.sample(), 100, [p]))


def test_missing_venue_trading_veto(trader):
    s = trader.s
    replay(s)
    for m in ("BN.P", "BY.P"):
        s.last.pop(m + ".trade")
    assert "perp coverage" in evaluate(s, trader, T)["gates"]
