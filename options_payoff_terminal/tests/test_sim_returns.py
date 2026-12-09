import numpy as np

from engine.portfolio_risk import correlation_matrix
from engine.sim_returns import simulate_returns


def test_reproducible_and_structured():
    a, b = simulate_returns(seed=3), simulate_returns(seed=3)
    assert all(np.array_equal(a[k], b[k]) for k in a) and not np.array_equal(a["SPY"], simulate_returns(seed=4)["SPY"])
    names, C = correlation_matrix(a)
    i = {n: k for k, n in enumerate(names)}
    assert C[i["SPY"], i["ES"]] > 0.95 and C[i["QQQ"], i["NQ"]] > 0.9      # index-linked pairs
    assert C[i["AAPL"], i["SPY"]] < C[i["SPY"], i["ES"]]                   # single names less tied


def test_subset_keeps_same_series():
    full, sub = simulate_returns(seed=5), simulate_returns(["AAPL", "ES"], seed=5)
    assert set(sub) == {"AAPL", "ES"} and np.array_equal(sub["AAPL"], full["AAPL"])
