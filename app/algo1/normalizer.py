from math import tanh
from statistics import median


def clip(x, lo=-100, hi=100):
    return min(hi, max(lo, x))


def sign(x):
    return (x > 0) - (x < 0)


def rank(x, history):
    values = [z for z in history[-672:] if z is not None]
    if x is None or len(values) < 20:
        return None
    return 100 * (sum(z < x for z in values) + 0.5 * values.count(x)) / len(values)


def signed(x, history):
    values = [abs(z) for z in history[-672:] if z is not None]
    if x is None or len(values) < 20:
        return None
    return 100 * tanh(0.75 * x / max(1e-9, median(values)))


def group(name, weights, t, items):
    result = []
    total = 0
    score = 0
    for k, (raw, units, norm, lookback, evidence, *quality) in items.items():
        w = weights[name][k]
        q = (quality[0] if quality else 1) if norm is not None else 0
        if norm is not None:
            norm = clip(norm, 0 if name in ("pressure", "entry", "exit") else -100)
            total += w * q
            score += norm * w * q
        result.append(
            dict(
                key=k,
                raw=raw,
                units=units,
                score=norm,
                time=t,
                lookback=lookback,
                evidence=evidence,
                valid=norm is not None,
                quality=q,
                weight=w,
                effective=w * q,
            )
        )
    for r in result:
        r["effective"] = 100 * r["effective"] / total if total else 0
    return dict(
        score=round(score / total, 2) if total else None,
        coverage=round(total, 3),
        features=result,
    )
