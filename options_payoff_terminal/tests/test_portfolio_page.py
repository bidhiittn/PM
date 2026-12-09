import numpy as np
import pytest

from engine.sim_returns import simulate_returns
from ui.portfolio_page import (build_demo_ledger, corr_options, exposure_options, exposures_by_underlying,
                               overlap_rows, risk_view, rows_for, step_ticks, thread_rows, what_if)


def test_demo_ledger_is_consistent():
    L = build_demo_ledger()
    assert set(g.asset_class for g in L.holdings.values()) == {"equity", "etf", "option", "future"}
    s = L.summary()
    assert s["nlv"] > 0 and s["init_margin"] >= s["maint_margin"] > 0
    assert sum(r["mv"] for r in rows_for(L, "(none)")) == pytest.approx(sum(r["mv"] for r in rows_for(L, "asset_class")))


def test_ticks_emit_only_changed_and_nlv_tracks():
    L = build_demo_ledger()
    seen = []
    L.subscribe(seen.append)
    before = L.nlv
    changed = step_ticks(L, np.random.default_rng(3))
    assert changed and all(s <= changed for s in seen)
    assert L.nlv != before


def test_thread_rows_demo_wheel():
    (r,) = thread_rows(__import__("ui.portfolio_page", fromlist=["x"]).demo_fills(), "2026-11-17", {("stock",): 50.0})
    assert r["name"] == "DEMO · Covered call" and r["rolls"] == 1 and r["basis"] == "46.00"


def test_overlap_finds_stock_plus_option():
    rows = overlap_rows(build_demo_ledger())
    (aapl,) = [r for r in rows if r["underlying"] == "AAPL"]
    assert aapl["via"] == "equity + option" and 0 < aapl["offset"] < 1
    assert abs(sum(exposures_by_underlying(build_demo_ledger()).values()) - build_demo_ledger().net_exposure) < 1e-6


def test_risk_view_and_whatif_direction():
    L, rets = build_demo_ledger(), simulate_returns()
    rv = risk_view(L, rets)
    assert rv["vol_d"] > 0 and rv["var95"] == pytest.approx(1.645 * rv["vol_d"]) and rv["max_dd"] <= 0
    net_long = L.net_exposure > 0
    buy, sell = what_if(L, rets, "QQQ", 500), what_if(L, rets, "QQQ", -500)
    # adding exposure in the direction of the existing net bet raises vol; the opposite lowers it
    assert (buy["vol_after"] > buy["vol_before"]) == net_long and (sell["vol_after"] > sell["vol_before"]) != net_long
    assert buy["cushion_after"] < buy["cushion_before"]


def test_whatif_is_pure_and_chart_options_shape():
    L, rets = build_demo_ledger(), simulate_returns()
    snap = (L.nlv, L.cash, dict((k, h.qty) for k, h in L.holdings.items()))
    what_if(L, rets, "ES", 3)
    assert (L.nlv, L.cash, dict((k, h.qty) for k, h in L.holdings.items())) == snap
    names = sorted(rets)
    assert len(corr_options(names, np.eye(len(names)))["series"][0]["data"]) == len(names) ** 2
    assert len(exposure_options({"A": 1.0, "B": -2.0})["series"][0]["data"]) == 2
