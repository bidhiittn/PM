"""
engine/sim_returns.py
======================
Deterministic SIMULATED daily returns (one-factor model) used until real
price history is connected. Gives the portfolio analytics (correlation,
covariance, VaR, what-if) realistic structure: a shared market factor plus
idiosyncratic noise, so highly index-linked names correlate strongly.
Not market data.
"""
from __future__ import annotations

import numpy as np

# symbol -> (beta to market factor, idiosyncratic daily vol)
FACTOR_MODEL = {
    "AAPL": (1.20, 0.0080), "MSFT": (1.10, 0.0070), "SPY": (1.00, 0.0008),
    "QQQ": (1.25, 0.0030), "ES": (1.00, 0.0008), "NQ": (1.25, 0.0030),
}
MARKET_VOL = 0.0095


def simulate_returns(symbols=None, n: int = 252, seed: int = 11) -> dict[str, np.ndarray]:
    """{symbol: daily returns[n]} from a one-factor model; reproducible by seed."""
    symbols = list(symbols or FACTOR_MODEL)
    rng = np.random.default_rng(seed)
    f = rng.normal(0.0003, MARKET_VOL, n)                 # shared market factor
    out = {}
    for s in sorted(FACTOR_MODEL):                        # fixed draw order => stable per seed
        beta, idio = FACTOR_MODEL[s]
        out[s] = beta * f + rng.normal(0.0, idio, n)
    return {s: out[s] for s in symbols}
