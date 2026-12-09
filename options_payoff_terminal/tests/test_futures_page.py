import numpy as np
import pytest

from ui.futures_page import _chart_options, _levels_html, compute_view


def base(**kw):
    a = dict(symbol="ES", qty=1, entry=5000.0, mark=5010.0, fee_per_side=2.5, equity=30000.0,
             stop=4980.0, target=5060.0)
    a.update(kw)
    return compute_view(**a)


def test_basic_long():
    v = base()
    assert v["unrealized"] == 500.0 and v["breakeven"] == pytest.approx(5000.1)
    assert v["liquidation"] == pytest.approx(5010.0 - 10000 / 50)          # equity cushion from the mark
    assert v["bracket"].risk_reward == pytest.approx(3.0)
    assert v["grid"][0] <= v["liquidation"] <= v["grid"][-1]               # level always plotted
    assert len(_chart_options(v, 5010.0, 4980.0, 5060.0)["series"][0]["markLine"]["data"]) == 6


def test_ladder_reaverages_and_moves_liquidation():
    v = base(qty=1, ladder=[(1, 4980.0), (2, 4960.0)])
    assert v["scaled"] and v["position"].qty == 4
    assert v["position"].entry == pytest.approx((5000 + 4980 + 2 * 4960) / 4)
    assert v["init_margin"] == 4 * 22000 and not np.allclose(v["pnl"], v["pnl_base"])
    # scaling out to flat keeps a flat, finite view
    assert base(qty=2, ladder=[(-2, 5005.0)])["position"].qty == 0


def test_option_overlay_protective_put():
    opt = dict(kind="put", strike=4950.0, qty=1, iv=0.2, dte=30, premium=0.0)
    v = base(option=opt)
    assert v["auto_premium"] > 0 and v["comp_expiry"] is not None
    left = v["grid"] < 4900                                                # below strike the hedge flattens losses
    slope = np.diff(v["comp_expiry"][left]) / np.diff(v["grid"][left])
    assert np.allclose(slope[np.isfinite(slope)], 0.0, atol=1e-6)
    assert base(option=dict(opt, qty=0))["comp_expiry"] is None


def test_roll_analysis_and_levels():
    v = base(qty=2, equity=80000.0, roll=dict(front=5010.0, back=5050.0, days_between=91, days_front=30, spot=4990.0, q=0.013))
    assert v["roll"].spread == 40.0 and v["roll_fees"] == 2 * 2.5 * 2 and v["roll_basis_dollars"] == 2 * 2000.0
    names = [r[0] for r in v["levels"]]
    assert names == [n for _, n in sorted(zip([r[1] for r in v["levels"]], names))]   # sorted by price
    assert "Margin call" in _levels_html(v)


def test_short_and_flat():
    v = base(qty=-1, daily_loss=1000.0)
    assert v["liquidation"] > 5010.0 and v["daily_limit_px"] == pytest.approx(5000.0 + 1000 / 50)
    f = base(qty=0)
    assert f["liquidation"] is None and f["unrealized"] == 0.0 and f["bracket"] is None


def test_margin_deficit_is_a_state_not_a_price():
    v = base(qty=3, equity=30000.0)                       # maint 60k > equity 30k
    assert v["in_margin_call"] and v["liquidation"] is None and v["excess_liquidity"] < 0
    ok = base(qty=1, equity=30000.0)
    assert not ok["in_margin_call"] and ok["liquidation"] < 5010.0
