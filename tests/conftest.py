import pytest

from app.algo2.paper_trader import Trader
from app.config import Settings
from app.state.market_state import MARKETS, Market

T = 1800000000
META = dict(decimals=5, leverage=40, tiers=[(0, 40), (5000000, 20)])


class Clock:
    def __init__(self):
        self.t = T

    def __call__(self):
        return self.t


def quote(s, px=100000, size=30):
    for k, v in dict(
        mid=px, mark=px, oracle=px, oi=50000, funding=0.00001, meta=META, trade=px
    ).items():
        s.put("HL." + k, v)
    s.put("HL.15m", int(s.clock() // 900) * 900 - 900)
    s.put("q.fx", 1)
    s.put("USDT.fx", 1)
    s.book([(px - 1, size, 2)], [(px + 1, size, 2)], s.clock())


def signal(side=1, urgency=0):
    return dict(
        atr=250,
        direction={"score": 65 * side},
        pressure={"score": 65},
        persistence={"score": 55},
        long={"score": 70},
        short={"score": 70},
        exit_long={"score": urgency},
        exit_short={"score": urgency},
        patterns=[],
        trend=side,
        gates=[],
    )


def replay(s, d=1):
    quote(s)
    for m in MARKETS:
        s.put(m + ".trade", 100000)
        s.put(m + ".mid", 100000 + (30 * d if m == "CB.S" else 0))
    for i in range(730, 0, -1):
        t = T - i * 900
        p = 100000 - d * (i - 1) * 35
        s.candles[900][t] = dict(
            time=t, open=p - 35 * d, close=p, high=p + 90, low=p - 90, volume=3
        )
        if i <= 672:
            s.bars.append(
                dict(
                    t=t,
                    flow={m: [20000 * d, 100000, 1, 20000 * d] for m in MARKETS},
                    premium=d,
                    mark=p,
                    mid=p,
                    oracle=p,
                    oi={"HL": 50000 - 30 * i},
                    funding={"HL": 0.00001},
                    liq={"BN.P": 0, "BY.P": 0},
                )
            )
    for i in range(1440, 0, -1):
        s.minutes.append(
            dict(
                t=T - i * 60,
                flow={"HL": [500, 1000, 1, 500]},
                profile={100000: 1},
                oracle=100000,
            )
        )
    for i in range(10, 0, -1):
        s.book_history.append((T - i, 5, 5))


@pytest.fixture
def market():
    return Market(Clock())


@pytest.fixture
def trader(market):
    quote(market)
    return Trader(market, Settings(auto_trade_enabled=True))
