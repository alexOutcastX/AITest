"""Black-Scholes pricing, implied volatility and Greeks (European, no dividends)."""
from __future__ import annotations

import math
from dataclasses import dataclass

SQRT2PI = math.sqrt(2 * math.pi)


def _cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT2PI


def bs_price(S: float, K: float, T: float, r: float, sigma: float, kind: str) -> float:
    if T <= 0 or sigma <= 0:
        return max(0.0, S - K) if kind == "CE" else max(0.0, K - S)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if kind == "CE":
        return S * _cdf(d1) - K * math.exp(-r * T) * _cdf(d2)
    return K * math.exp(-r * T) * _cdf(-d2) - S * _cdf(-d1)


def implied_vol(price: float, S: float, K: float, T: float, r: float, kind: str) -> float | None:
    if price <= 0 or T <= 0 or S <= 0:
        return None
    intrinsic = max(0.0, S - K * math.exp(-r * T)) if kind == "CE" else max(0.0, K * math.exp(-r * T) - S)
    if price < intrinsic - 0.05:
        return None
    lo, hi = 0.005, 3.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs_price(S, K, T, r, mid, kind) > price:
            hi = mid
        else:
            lo = mid
    iv = (lo + hi) / 2
    return iv if iv < 2.99 else None


@dataclass
class Greeks:
    iv: float  # decimal
    delta: float
    gamma: float
    theta: float  # per calendar day, in premium points
    vega: float  # per 1 vol point

    def to_dict(self) -> dict:
        return {k: round(v, 5) for k, v in self.__dict__.items()}


def greeks(S: float, K: float, T: float, r: float, sigma: float, kind: str) -> Greeks:
    T = max(T, 1e-6)
    sq = math.sqrt(T)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sq)
    d2 = d1 - sigma * sq
    gamma = _pdf(d1) / (S * sigma * sq)
    vega = S * _pdf(d1) * sq / 100
    if kind == "CE":
        delta = _cdf(d1)
        theta = (-S * _pdf(d1) * sigma / (2 * sq) - r * K * math.exp(-r * T) * _cdf(d2)) / 365
    else:
        delta = _cdf(d1) - 1
        theta = (-S * _pdf(d1) * sigma / (2 * sq) + r * K * math.exp(-r * T) * _cdf(-d2)) / 365
    return Greeks(sigma, delta, gamma, theta, vega)


def project_premium(prem: float, g: Greeks, dS: float, minutes: float) -> float:
    """Second-order premium estimate after an underlying move ``dS`` over ``minutes``
    of market time. A calendar day's theta is assumed to decay across the 375
    minutes of one trading session."""
    return max(0.05, prem + g.delta * dS + 0.5 * g.gamma * dS * dS + g.theta * minutes / 375)
