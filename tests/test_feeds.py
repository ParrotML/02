from datetime import datetime, timezone

import pytest
from conftest import T

from app.collectors import binance, bybit, coinbase, okx
from app.collectors import hyperliquid as hl


def test_hl(market):
    s = market
    x = dict(
        coin="BTC",
        time=T * 1000,
        tid=1,
        px="100",
        sz=".1",
        side="A",
        users=["buyer", "seller"],
    )
    hl.parse(s, dict(channel="trades", data=[x, x, {**x, "tid": 2, "side": "X"}]))
    assert (
        s.vol["HL"][0] == -10
        and s.wallets["buyer"][0][1] == s.wallets["seller"][0][2] == 10
    )
    bid = dict(px="98", sz="1", n=2)
    ask = dict(px="102", sz="2", n=3)
    hl.parse(s, dict(channel="l2Book", data=dict(time=T * 1000, levels=[[bid], [ask]])))
    assert s.get("HL.book")[1][0] == (102, 2, 3)
    for pair, value in [([bid, ask], 100), ([None, ask], None)]:
        hl.parse(s, dict(channel="bbo", data=dict(time=T * 1000, bbo=pair)))
        assert s.get("HL.mid") == value
    hl.parse(
        s,
        dict(
            channel="activeAssetCtx",
            data=dict(ctx={"openInterest": "10", "oraclePx": "234"}),
        ),
    )
    assert s.get("HL.oi") == 10 and s.get("HL.impact") is None
    hl.parse(
        s,
        dict(
            channel="candle",
            data=dict(i="15m", t=T * 1000, o="99", h="104", l="98", c="103", v="10"),
        ),
    )
    assert s.candles[900][T]["close"] == 103


def test_metadata():
    meta = dict(
        universe=[dict(name="BTC", szDecimals=5, maxLeverage=40, marginTableId=56)],
        marginTables=[
            [
                56,
                dict(
                    marginTiers=[
                        dict(lowerBound="0", maxLeverage=40),
                        dict(lowerBound="100", maxLeverage=10),
                    ]
                ),
            ]
        ],
    )
    assert hl.contract(meta)[1]["tiers"] == [(0, 40), (100, 10)]
    meta["marginTables"] = []
    with pytest.raises(ValueError):
        hl.contract(meta)


def test_binance(market):
    s = market
    binance.parse(
        s, dict(data=dict(e="aggTrade", T=T * 1000, a=1, p="100", q="3", m=True)), True
    )
    assert s.vol["BN.P"][0] == -300
    binance.parse(s, dict(data=dict(s="USDCUSDT", a="1.03", b="1.01")))
    assert (
        s.fx()["usd"] == pytest.approx(1 / 1.02)
        and s.fx()["proxy"]
        and s.fx()["dislocated"]
    )
    s.put("USDC.fx", 0.999)
    assert s.fx()["usd"] == pytest.approx(0.999 / 1.02)
    s.put("USDT.fx", 1.02)
    assert s.fx()["usd"] == 1.02
    s.clock.t += 121
    assert not s.fx()["usd"]


def test_bybit_delta(market):
    p = bybit.Parser("BY.P")
    s = market

    def send(kind, **d):
        p(s, dict(topic="tickers.BTCUSDT", type=kind, ts=s.clock() * 1000, data=d))

    send("snapshot", bid1Price="91", ask1Price="99", openInterest="12")
    s.clock.t += 1
    send("delta", bid1Price="93")
    assert s.get("BY.P.mid") == 96 and s.last["BY.P.oi"].ts == T
    p.reset()
    send("delta", bid1Price="85")
    assert s.get("BY.P.mid") == 96
    p(
        s,
        dict(topic="allLiquidation.BTCUSDT", data=[dict(T=T * 1000, S="Buy", v="1.2")]),
    )
    assert s.liquidations["BY.P"] == 1.2


def test_contract_maker(market):
    s = market
    s.put("OK.contract", 0.01)
    okx.parse(
        s,
        dict(
            arg={"channel": "trades"},
            data=[
                dict(
                    instId="BTC-USDT-SWAP",
                    ts=T * 1000,
                    tradeId="x",
                    px="500",
                    sz="20",
                    side="buy",
                )
            ],
        ),
    )
    assert s.vol["OK.P"][2] == 0.2
    coinbase.parse(
        s,
        dict(
            type="match",
            time=datetime.fromtimestamp(T, timezone.utc).isoformat(),
            product_id="BTC-USD",
            trade_id=1,
            side="buy",
            price="100",
            size="2",
        ),
    )
    assert s.vol["CB.S"][0] == -200


def test_aggregation_and_gap(market):
    s = market
    s.streams["HL"] = "HL"
    for i in range(15):
        s.put("HL.pulse", True)
        s.trade("HL", s.clock(), i, 10, 1, 1)
        s.trade("HL", s.clock() - 61, "late", 100, 10, -1)
        s.clock.t += 60
        s.advance()
    assert s.bars[0]["flow"]["HL"] == [150, 150, 15, 150, 150]
    s.clock.t += 1800
    s.advance()
    assert s.gaps and not s.minutes[-1]["flow"] and len(s.bars) == 1


def test_matched_wallet_changes(market):
    s = market
    s.put("HL.mark", 100000)
    for i in range(6):
        u = str(i)
        s.trade("HL", T, i, 100000, 1, 1, [u])
        s.positions[u] = [
            dict(size=1, time=T - 60, liq=None),
            dict(size=2, time=T, liq=98000),
        ]
    s.trade("HL", T, "new", 100000, 100, 1, ["new"])
    s.positions["new"] = [dict(size=100, time=T, liq=None)]
    sample = s.sample()
    assert (
        sample["matched"] == 6
        and sample["delta"] == 6
        and sample["clusters"]["3"] == [12, 0]
    )
    s.clock.t += 140
    assert s.sample()["delta"] is None
