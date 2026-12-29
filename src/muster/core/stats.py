"""Beta statistics for catch rates.

A catch rate is a proportion measured on few drills, so a point estimate alone would
let one unlucky week flip a team into (or out of) extra protection. Muster uses a
Beta(1,1) prior: ``c`` catches in ``n`` drills gives ``(c + 1) / (n + 2)``, and every
steering decision is stated as a probability over the posterior, with an 80% range
shown next to it.

Implemented on the standard library -- the regularised incomplete beta function by
Lentz's continued fraction -- so the decision path carries no SciPy dependency and
gives identical answers on every platform.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

PRIOR_ALPHA = 1.0
PRIOR_BETA = 1.0

_MAX_ITER = 400
_EPS = 1e-14
_TINY = 1e-300


def _log_beta(a: float, b: float) -> float:
    return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Lentz's method)."""
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < _TINY:
        d = _TINY
    d = 1.0 / d
    h = d
    for m in range(1, _MAX_ITER + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < _TINY:
            d = _TINY
        c = 1.0 + aa / c
        if abs(c) < _TINY:
            c = _TINY
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < _TINY:
            d = _TINY
        c = 1.0 + aa / c
        if abs(c) < _TINY:
            c = _TINY
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            break
    return h


def beta_cdf(x: float, alpha: float, beta: float) -> float:
    """P(X <= x) for X ~ Beta(alpha, beta)."""
    if not 0.0 <= x <= 1.0:
        raise ValueError("x must lie in [0, 1]")
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_front = alpha * math.log(x) + beta * math.log1p(-x) - _log_beta(alpha, beta)
    front = math.exp(log_front)
    if x < (alpha + 1.0) / (alpha + beta + 2.0):
        return front * _betacf(alpha, beta, x) / alpha
    return 1.0 - front * _betacf(beta, alpha, 1.0 - x) / beta


def beta_quantile(p: float, alpha: float, beta: float) -> float:
    """Inverse CDF by bisection: monotone, branch-free, good to ~1e-10."""
    if not 0.0 <= p <= 1.0:
        raise ValueError("p must lie in [0, 1]")
    if p == 0.0:
        return 0.0
    if p == 1.0:
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(200):
        mid = (low + high) / 2.0
        if beta_cdf(mid, alpha, beta) < p:
            low = mid
        else:
            high = mid
        if high - low < 1e-12:
            break
    return (low + high) / 2.0


@dataclass(frozen=True, slots=True)
class CatchRate:
    """A measured catch rate with the uncertainty kept attached to it."""

    catches: int
    drills: int
    credible_mass: float = 0.80

    def __post_init__(self) -> None:
        if self.catches < 0 or self.drills < 0:
            raise ValueError("catches and drills must be non-negative")
        if self.catches > self.drills:
            raise ValueError("catches cannot exceed drills")
        if not 0.0 < self.credible_mass < 1.0:
            raise ValueError("credible_mass must lie in (0, 1)")

    @property
    def alpha(self) -> float:
        return PRIOR_ALPHA + self.catches

    @property
    def beta(self) -> float:
        return PRIOR_BETA + (self.drills - self.catches)

    @property
    def estimate(self) -> float:
        """The headline number: (c + 1) / (n + 2)."""
        return (self.catches + PRIOR_ALPHA) / (self.drills + PRIOR_ALPHA + PRIOR_BETA)

    @property
    def interval(self) -> tuple[float, float]:
        """Equal-tailed credible interval carrying ``credible_mass``."""
        tail = (1.0 - self.credible_mass) / 2.0
        return (
            beta_quantile(tail, self.alpha, self.beta),
            beta_quantile(1.0 - tail, self.alpha, self.beta),
        )

    def probability_below(self, threshold: float) -> float:
        """P(true rate < threshold)."""
        return beta_cdf(threshold, self.alpha, self.beta)

    def probability_at_least(self, threshold: float) -> float:
        """P(true rate >= threshold)."""
        return 1.0 - beta_cdf(threshold, self.alpha, self.beta)

    def as_dict(self) -> dict[str, float | int]:
        low, high = self.interval
        return {
            "catches": self.catches,
            "drills": self.drills,
            "estimate": round(self.estimate, 4),
            "interval_low": round(low, 4),
            "interval_high": round(high, 4),
            "credible_mass": self.credible_mass,
        }
