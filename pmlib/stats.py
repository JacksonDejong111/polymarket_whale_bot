"""Statistics used by the gate. Written out rather than pulled from scipy so the
exact tie handling and resampling scheme are visible and auditable."""

import math
import random


def ranks(xs):
    """Average ranks, ties shared. Ties matter here: many wallets have identical
    round-number returns and competition ranking would fake precision."""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            out[order[k]] = avg
        i = j + 1
    return out


def pearson(x, y):
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = math.sqrt(sum((a - mx) ** 2 for a in x))
    dy = math.sqrt(sum((b - my) ** 2 for b in y))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def spearman(x, y):
    if len(x) < 3:
        return None
    return pearson(ranks(x), ranks(y))


def spearman_pvalue(rho, n):
    """Two-sided p via the t approximation. Valid for n well above ~20."""
    if rho is None or n < 10 or abs(rho) >= 1:
        return None
    t = rho * math.sqrt((n - 2) / (1 - rho * rho))
    return 2 * (1 - _t_cdf(abs(t), n - 2))


def _t_cdf(t, df):
    x = df / (df + t * t)
    ib = _betainc(df / 2.0, 0.5, x)
    return 1 - 0.5 * ib


def _betainc(a, b, x):
    """Regularised incomplete beta via continued fraction.

    The continued fraction only converges well for x below (a+1)/(a+b+2). For a
    spearman t-test x is df/(df+t^2), which sits just under 1 whenever rho is
    near zero -- exactly the null case the gate has to get right -- so the
    symmetry relation I_x(a,b) = 1 - I_(1-x)(b,a) is required, not optional.
    Without it a true null returned p=0.34 instead of p=0.98.
    """
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    if x > (a + 1) / (a + b + 2):
        return 1.0 - _betainc(b, a, 1.0 - x)
    lbeta = math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)
    front = math.exp(math.log(x) * a + math.log(1 - x) * b - lbeta) / a
    f, c, d = 1.0, 1.0, 0.0
    for i in range(200):
        m = i // 2
        if i == 0:
            num = 1.0
        elif i % 2 == 0:
            num = (m * (b - m) * x) / ((a + 2 * m - 1) * (a + 2 * m))
        else:
            num = -((a + m) * (a + b + m) * x) / ((a + 2 * m) * (a + 2 * m + 1))
        d = 1.0 + num * d
        d = 1e-30 if abs(d) < 1e-30 else d
        d = 1.0 / d
        c = 1.0 + num / c
        c = 1e-30 if abs(c) < 1e-30 else c
        f *= c * d
        if abs(1.0 - c * d) < 1e-10:
            break
    return front * (f - 1.0)


def mean(xs):
    return sum(xs) / len(xs) if xs else None


def median(xs):
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def trimmed_mean(xs, pct=0.10):
    """Mean with the top and bottom pct trimmed. Return per dollar risked has a
    very heavy right tail -- a single position can return +7 -- so the plain mean
    of a small group can be set by one or two wallets."""
    if not xs:
        return None
    s = sorted(xs)
    c = int(len(s) * pct)
    core = s[c:len(s) - c] if len(s) - 2 * c > 0 else s
    return mean(core)


def bootstrap_median_diff(group, population, iters=2000, seed=13):
    """CI for median(group) - median(population). The median is the honest
    summary when the mean is outlier-driven: it answers "what does a TYPICAL
    wallet in this group do", which is the question a copier actually faces."""
    if len(group) < 3 or len(population) < 3:
        return None, None, None
    rng = random.Random(seed)
    obs = median(group) - median(population)
    ng, npop = len(group), len(population)
    diffs = []
    for _ in range(iters):
        g = median([group[rng.randrange(ng)] for _ in range(ng)])
        p = median([population[rng.randrange(npop)] for _ in range(npop)])
        diffs.append(g - p)
    diffs.sort()
    return obs, diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs)) - 1]


def outlier_sensitivity(xs, drops=(0, 1, 2, 5, 10)):
    """Mean after removing the k largest values, for each k. If the mean flips
    sign after dropping one or two, the mean is not describing the group."""
    s = sorted(xs, reverse=True)
    out = {}
    for k in drops:
        if len(s) - k >= 3:
            out[k] = mean(s[k:])
    return out


def bootstrap_mean_diff(group, population, iters=2000, seed=7):
    """CI for mean(group) - mean(population), resampling both independently.
    Returns (diff, lo, hi, p_two_sided) where p is the share of resamples with
    the opposite sign -- a crude but assumption-light two-sided test."""
    if len(group) < 3 or len(population) < 3:
        return None, None, None, None
    rng = random.Random(seed)
    obs = mean(group) - mean(population)
    diffs = []
    ng, npop = len(group), len(population)
    for _ in range(iters):
        g = mean([group[rng.randrange(ng)] for _ in range(ng)])
        p = mean([population[rng.randrange(npop)] for _ in range(npop)])
        diffs.append(g - p)
    diffs.sort()
    lo = diffs[int(0.025 * len(diffs))]
    hi = diffs[int(0.975 * len(diffs)) - 1]
    if obs > 0:
        opposite = sum(1 for d in diffs if d <= 0)
    else:
        opposite = sum(1 for d in diffs if d >= 0)
    p = min(2.0 * opposite / len(diffs), 1.0)
    return obs, lo, hi, p
