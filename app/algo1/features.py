import math
import statistics

from app.state.market_state import MARKETS, PERPS, SPOTS


def chart(s, end):
    out = []
    t = end - 900
    while t in s.candles[900] and len(out) < 800:
        out.append(s.candles[900][t])
        t -= 900
    return out[::-1]


def atr(c):
    if len(c) < 15:
        return None
    return (
        sum(
            max(x["high"], y["close"]) - min(x["low"], y["close"])
            for x, y in zip(c[-14:], c[-15:-1])
        )
        / 14
    )


def vwap(c):
    v = sum(x["volume"] for x in c)
    return (
        sum(x["volume"] * (x["high"] + x["low"] + x["close"]) / 3 for x in c) / v
        if v
        else None
    )


def momentum(c, scale, weights):
    if len(c) <= max(weights) or not scale:
        return None
    return sum(
        w
        * 100
        * math.tanh(
            math.log(c[-1]["close"] / c[-1 - i]["close"])
            * c[-1]["close"]
            / (scale * math.sqrt(i))
        )
        for i, w in weights.items()
    )


def flows(b, n):
    if len(b) < n or b[-n]["t"] != b[-1]["t"] - (n - 1) * 900:
        return {}
    out = {}
    for m in MARKETS:
        if all(m in x["flow"] for x in b[-n:]):
            net, vol = [sum(x["flow"][m][i] for x in b[-n:]) for i in (0, 1)]
            if vol:
                out[m] = net / vol
    return out


def avg(items):
    seq = [x for x in items if x is not None]
    return statistics.fmean(seq) if seq else None


def flow_score(f):
    spot = avg([f.get(m) for m in SPOTS])
    perp = avg([f.get(m) for m in PERPS])
    if None in (spot, perp, f.get("HL")):
        return None
    return (
        100
        * math.tanh(6 * (0.5 * spot + 0.3 * perp + 0.2 * f["HL"]))
        * (1 if spot * perp >= 0 else 0.65)
    )


def oi(b, n):
    if len(b) <= n or b[-1]["t"] - b[-1 - n]["t"] != n * 900:
        return None
    return avg(
        [
            b[-1]["oi"][m] / old - 1
            for m, old in b[-n - 1]["oi"].items()
            if old and b[-1]["oi"].get(m)
        ]
    )


def profile(s, end):
    rows = [r for r in s.minutes if end - 86400 <= r["t"] < end]
    if len(rows) != 1440 or not all(r["profile"] for r in rows):
        return None
    bins = {}
    for row in rows:
        for k, v in row["profile"].items():
            bins[int(k)] = bins.get(int(k), 0) + v
    levels = sorted(bins)
    poc = max(levels, key=bins.get)
    i = j = levels.index(poc)
    v = bins[poc]
    threshold = 0.70 * sum(bins.values())
    while v < threshold:
        if j == len(levels) - 1 or (i and bins[levels[i - 1]] >= bins[levels[j + 1]]):
            i -= 1
            v += bins[levels[i]]
        else:
            j += 1
            v += bins[levels[j]]
    return dict(poc=poc, val=levels[i], vah=levels[j])


def windows(c, b):
    """Context from closed buckets only. Do not bridge gaps in either series."""
    result = {}
    for n in (4, 16, 48, 96, 672):
        item = {
            "flow": flows(b, n),
            "oi_change": oi(b, n),
            "log_return": None,
            "realized_vol": None,
        }
        if len(c) > n:
            moves = [
                math.log(x["close"] / y["close"])
                for x, y in zip(c[-n:], c[-n - 1 : -1])
            ]
            item.update(
                log_return=sum(moves), realized_vol=math.sqrt(sum(x * x for x in moves))
            )
        result[str(n // 4) + "h"] = item
    return result
