from decimal import Decimal, ROUND_CEILING


def conformal_rank(count, alpha):
    coverage = Decimal(1) - Decimal(str(alpha))
    return int((coverage * (count + 1)).to_integral_value(rounding=ROUND_CEILING))


def threshold(scores, alpha):
    ordered = sorted(scores)
    rank = conformal_rank(len(ordered), alpha)
    supported = rank <= len(ordered)
    return dict(samples=len(ordered), rank=rank, supported=supported,
                threshold=ordered[rank - 1] if supported else None)
