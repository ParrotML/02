import math

from .features import atr, flows, vwap
from .normalizer import rank, sign


def detect(c, b, sample, scale, previous=()):
    if len(c) < 50 or not scale:
        return []
    t = c[-1]["time"]
    px = c[-1]["close"]
    found = {}

    def add(name, d, start, level, invalid, test, evidence, confirmed=False):
        key = f"{name}-{start}-{d}"
        found[key] = dict(
            id=key,
            name=name,
            direction=d,
            time=start,
            age=(t - start) // 900,
            level=level,
            invalid=invalid,
            condition=test,
            evidence=evidence,
            state="confirmed" if confirmed else "forming",
            coverage=sample["covered"] / max(1, sample["tracked"])
            if "Wallet" in name
            else 1,
        )

    for d in (1, -1):
        hi = "high" if d > 0 else "low"
        lo = "low" if d > 0 else "high"

        def extreme(seq, k, direction):
            return max(seq, key=lambda x: direction * x[k])[k]

        for n in (16, 48):
            for age in range(3):
                i = len(c) - 1 - age
                if i < n:
                    continue
                r = c[i]
                level = extreme(c[i - n : i], lo, -d)
                wick = min(d * r["open"], d * r["close"]) - d * r[lo]
                if d * (level - r[lo]) > 0 and wick > 0.3 * (r["high"] - r["low"]):
                    add(
                        f"Sweep {n}",
                        d,
                        r["time"],
                        level,
                        r[lo],
                        "Reclaim within three closes",
                        f"Wick {wick:.1f}, prior extreme {level}",
                        any(d * (x["close"] - level) > 0 for x in c[i:]),
                    )
                    break
        for age in (2, 1):
            level = extreme(c[-48 - age : -age], hi, d)
            vw = vwap(c[-age:])
            if (
                vw
                and all(d * (x["close"] - level) > 0 for x in c[-age:])
                and d * (px - vw) >= 0
            ):
                add(
                    "Value acceptance",
                    d,
                    c[-age]["time"],
                    level,
                    level,
                    "Two closes outside 12h range above/below anchored VWAP",
                    f"Anchored VWAP {vw:.2f}",
                    age == 2,
                )
                break
        impulse = d * (c[-5]["close"] - c[-9]["close"])
        base = extreme(c[-4:-1], lo, -d)
        cap = extreme(c[-4:-1], hi, d)
        if (
            impulse > 3 * scale
            and abs(cap - base) < 1.5 * scale
            and 0 <= d * (c[-5]["close"] - base) < 0.4 * impulse
        ):
            add(
                "Flag",
                d,
                c[-5]["time"],
                cap,
                base,
                "Close beyond flag",
                f"Impulse {impulse / scale:.1f} ATR",
                d * (px - cap) > 0,
            )
        swings = [
            i
            for i in range(max(2, len(c) - 48), len(c) - 2)
            if all(d * (c[i][lo] - c[j][lo]) < 0 for j in (i - 2, i - 1, i + 1, i + 2))
        ]
        if len(swings) >= 2:
            i, j = swings[-2:]
            a, e = c[i], c[j]
            flow = {r["t"]: r["flow"]["HL"][0] for r in b if "HL" in r["flow"]}
            if (
                j - i >= 3
                and abs(a[lo] - e[lo]) < 0.45 * scale
                and a["time"] in flow
                and e["time"] in flow
                and d * flow[a["time"]] < d * flow[e["time"]] <= 0
            ):
                neck = extreme(c[i : j + 1], hi, d)
                add(
                    "Double bottom" if d == 1 else "Double top",
                    d,
                    e["time"],
                    neck,
                    extreme([a, e], lo, -d),
                    "Break neckline",
                    f"Weaker taker pressure {flow[e['time']]:.0f} vs {flow[a['time']]:.0f}",
                    d * (px - neck) > 0,
                )
    f = flows(b, 3).get("HL")
    if f and abs(f) > 0.15 and abs(px - c[-4]["close"]) < 0.45 * scale:
        d = -sign(f)
        level = extreme(c[-3:], "high" if d > 0 else "low", d)
        add(
            "Absorption",
            d,
            c[-3]["time"],
            level,
            extreme(c[-3:], "low" if d > 0 else "high", -d),
            "Break against aggressive flow",
            f"45m signed share {f:.2f}",
        )
    if len(c) > 40:
        end = len(c)
        window = c[-694:]
        a = []
        w = []
        for i in range(20, len(window) + 1):
            seq = window[i - 20 : i]
            a.append(atr(seq))
            mean = sum(x["close"] for x in seq) / 20
            sd = math.sqrt(sum((x["close"] - mean) ** 2 for x in seq) / 20)
            w.append(4 * sd / mean)
        for k in (2, 1):
            if len(w) - k >= 20 and max(rank(a[-k], a[:-k]), rank(w[-k], w[:-k])) <= 15:
                low = min(r["low"] for r in c[-k - 11 : end - k + 1])
                high = max(r["high"] for r in c[-k - 11 : end - k + 1])
                d = 1 if px > high else -1 if px < low else 0
                add(
                    "Compression",
                    d,
                    c[-k]["time"],
                    [low, high],
                    low if d == 1 else high if d else None,
                    "Range break and expanding bandwidth",
                    "ATR and bandwidth in bottom 15%",
                    bool(d and w[-1] > w[-k]),
                )
                break
    longs, shorts = sample["clusters"].get("3", (0, 0))
    if longs + shorts >= 5 and max(longs, shorts) > 0.65 * (longs + shorts):
        add(
            "Wallet concentration",
            1 if shorts > longs else -1,
            t,
            None,
            None,
            "Observed sample skew above 65%",
            f"{longs:.2f} long / {shorts:.2f} short BTC within 3%",
            True,
        )
    for p in previous:
        if (
            p["state"] == "invalidated"
            or p["time"] < t - 12 * 900
            or not p["direction"]
            or p["invalid"] is None
        ):
            continue
        if (
            p["state"] == "forming"
            and p["name"].startswith("Sweep")
            and t - p["time"] >= 3 * 900
        ):
            found[p["id"]] = dict(p, state="invalidated", age=3)
        if p["state"] == "confirmed" or p["name"] == "Absorption":
            q = found.setdefault(p["id"], dict(p, age=(t - p["time"]) // 900))
            if p["name"] == "Absorption" and p["direction"] * (px - p["level"]) > 0:
                q["state"] = "confirmed"
    for p in found.values():
        if p["invalid"] and p["direction"] * (px - p["invalid"]) < 0:
            p["state"] = "invalidated"
    return list(found.values())
