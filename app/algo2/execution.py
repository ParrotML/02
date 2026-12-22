from decimal import ROUND_DOWN, ROUND_UP, Decimal


def D(x):
    return Decimal(str(x))


def quantity(q, meta):
    return D(q).quantize(D(1).scaleb(-meta["decimals"]), rounding=ROUND_DOWN)


def tick(price, meta):
    # HL permits integer prices and at most five significant figures for non-integers.
    return D(1).scaleb(min(0, max(meta["decimals"] - 6, D(price).adjusted() - 4)))


def round_price(price, meta, side):
    return price.quantize(
        tick(price, meta), rounding=ROUND_UP if side > 0 else ROUND_DOWN
    )


class Depth:
    def __init__(self, book):
        self.rows = {
            side: [[D(x[0]), D(x[1])] for x in row] for side, row in zip((-1, 1), book)
        }

    @property
    def mid(self):
        return (self.rows[1][0][0] + self.rows[-1][0][0]) / 2

    def walk(self, side, q, bps=0, consume=False):
        filled = cost = D(0)
        for row in self.rows[side]:
            n = min(q - filled, row[1])
            filled += n
            cost += n * row[0]
            if consume:
                row[1] -= n
            if filled >= q:
                break
        return filled, (cost / filled * (1 + side * D(bps) / 10000) if filled else D(0))

    def probe(self):
        result = None
        for amount in [10000, 50000, 100000, 250000, 500000, 1000000, 2000000]:
            q = amount / self.mid
            buy, a = self.walk(1, q)
            sell, b = self.walk(-1, q)
            if min(buy, sell) < q:
                break
            result = dict(
                usd=amount,
                buy_bps=float((a / self.mid - 1) * 10000),
                sell_bps=float((1 - b / self.mid) * 10000),
            )
        return result
