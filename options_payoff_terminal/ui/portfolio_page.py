"""
ui/portfolio_page.py
=====================
Portfolio workspace (route: /portfolio) over ``engine.portfolio``.

Everything on this page is SIMULATED (demo book, random-walk ticks, one-factor
return history) and badged as such by the shell. Analytics are pure helpers
(tested): exposure/overlap, risk view, and a pre-trade what-if that reprices
margin on a copy of the ledger. Real positions/quotes arrive later through
``Ledger`` events, so swapping the feed does not change this page.
"""
from __future__ import annotations

import copy

import numpy as np
from nicegui import ui

from engine import portfolio_risk as pr
from engine.lifecycle import Fill, build_threads
from engine.portfolio import Holding, Ledger
from engine.sim_returns import simulate_returns
from ui.futures_page import TABLE_CSS
from ui.shell import app_shell, kpi_html, make_kpis, money, money_c, panel, signed_color
from ui.theme import PALETTE

GROUPS = ["(none)", "asset_class", "underlying", "sleeve", "strategy"]
SIM_PRICES = {"AAPL": 190.0, "MSFT": 420.0, "SPY": 520.0, "QQQ": 450.0, "ES": 5200.0, "NQ": 18400.0}
MULT = {"ES": 50.0, "NQ": 20.0}
ASSET = {"ES": "future", "NQ": "future", "SPY": "etf", "QQQ": "etf"}


# --------------------------------------------------------------------------- data
def demo_fills() -> list[Fill]:
    """SIMULATED wheel history on a fictional ticker (CSP -> assignment -> rolled covered call)."""
    u = "DEMO"
    return [
        Fill("2026-09-08", u, "put", -1, 2.00, 50, "2026-10-02"),
        Fill("2026-10-02", u, "put", 1, 0.0, 50, "2026-10-02", note="assigned"),
        Fill("2026-10-02", u, "stock", 100, 50.0, note="assigned"),
        Fill("2026-10-05", u, "call", -1, 1.50, 52, "2026-10-30"),
        Fill("2026-10-28", u, "call", 1, 2.50, 52, "2026-10-30"),
        Fill("2026-10-28", u, "call", -1, 3.00, 54, "2026-11-20"),
    ]


def thread_rows(fills: list[Fill], as_of: str, marks: dict | None = None) -> list[dict]:
    out = []
    for t in build_threads(fills):
        basis, ar = t.adjusted_cost_basis(), t.annualized_return(as_of, marks)
        out.append({"name": f"{t.underlying} · {t.archetype}", "start": t.start, "end": t.end or "open",
                    "basis": "-" if basis is None else f"{basis:,.2f}", "rolls": len(t.rolls),
                    "pnl": round(t.net_pnl(marks), 2), "ann": "-" if ar is None else f"{ar:.1%}"})
    return out


def build_demo_ledger() -> Ledger:
    """Deterministic simulated book mixing all four asset classes."""
    L = Ledger(cash=250_000.0)
    L.borrow_rates["QQQ"] = 0.02
    h = Holding
    L.apply_fill(h("AAPL", "equity", "AAPL", 0, 0, beta=1.2, sleeve="Mega-cap tech", strategy="Core"), 300, 185.0, 1.0)
    L.apply_fill(h("MSFT", "equity", "MSFT", 0, 0, beta=1.1, sleeve="Mega-cap tech", strategy="Core"), 100, 410.0, 1.0)
    L.apply_fill(h("SPY", "etf", "SPY", 0, 0, beta=1.0, sleeve="Index", strategy="Hedge"), -100, 515.0, 1.0)
    L.apply_fill(h("ES", "future", "ES", 0, 0, multiplier=50.0, sleeve="Index", strategy="Directional"), 1, 5180.0, 2.5)
    L.apply_fill(h("NQ", "future", "NQ", 0, 0, multiplier=20.0, sleeve="Index", strategy="Directional"), -1, 18500.0, 2.5)
    L.apply_fill(h("AAPL 200C", "option", "AAPL", 0, 0, multiplier=100.0, strike=200.0, right="call",
                   delta=0.35, underlying_mark=190.0, beta=1.2, sleeve="Mega-cap tech",
                   strategy="Covered call", expiry="2026-12-18"), -3, 4.2, 3.0)
    for sym, px in SIM_PRICES.items():
        L.apply_tick(sym, px, underlying=sym in ("AAPL",))
    L.holdings["AAPL 200C"].mark = 4.6
    return L


def step_ticks(L: Ledger, rng: np.random.Generator, vol: float = 0.0008) -> set[str]:
    """One simulated tick burst: random-walk a random subset of symbols."""
    changed: set[str] = set()
    for sym in rng.choice(list(SIM_PRICES), size=3, replace=False):
        h = L.holdings.get(sym)
        if h is not None:
            px = round(h.mark * float(np.exp(rng.normal(0, vol))), 2)
            changed |= L.apply_tick(sym, px, underlying=(sym == "AAPL"))
    return changed


# --------------------------------------------------------------------------- analytics
def rows_for(L: Ledger, group: str) -> list[dict]:
    if group != "(none)":
        return [{"name": k, "count": g["count"], "mark": "", "mv": round(g["market_value"], 2),
                 "upnl": round(g["unrealized"], 2), "delta_usd": round(g["delta_notional"], 2)}
                for k, g in sorted(L.group_by(group).items())]
    return [{"name": h.symbol, "count": h.qty, "mark": h.mark, "mv": round(h.market_value, 2),
             "upnl": round(h.unrealized, 2), "delta_usd": round(h.delta_notional, 2)}
            for h in L.holdings.values()]


def exposures_by_underlying(L: Ledger) -> dict[str, float]:
    out: dict[str, float] = {}
    for h in L.holdings.values():
        out[h.underlying] = out.get(h.underlying, 0.0) + h.delta_notional
    return out


def overlap_rows(L: Ledger) -> list[dict]:
    """Underlyings carried through more than one instrument (stock + options,
    ETF + futures...) - where hidden concentration or offsetting hedges live."""
    by: dict[str, list[Holding]] = {}
    for h in L.holdings.values():
        by.setdefault(h.underlying, []).append(h)
    rows = []
    for u, hs in by.items():
        if len(hs) < 2:
            continue
        net = sum(h.delta_notional for h in hs)
        gross = sum(abs(h.delta_notional) for h in hs)
        rows.append({"underlying": u, "via": " + ".join(sorted({h.asset_class for h in hs})),
                     "net": net, "gross": gross, "offset": 1 - abs(net) / gross if gross else 0.0})
    return sorted(rows, key=lambda r: -r["gross"])


def risk_view(L: Ledger, rets: dict[str, np.ndarray]) -> dict:
    """Risk statistics from the simulated factor history applied to current exposures."""
    expo = exposures_by_underlying(L)
    names, cov = pr.covariance_matrix(rets)
    w = np.array([expo.get(n, 0.0) for n in names])
    pnl = sum(expo.get(n, 0.0) * np.asarray(rets[n]) for n in names)       # daily $ P&L series
    nlv = max(L.nlv, 1.0)
    r = pnl / nlv
    vol = float(np.sqrt(pr.portfolio_variance(w, cov)))
    return {"vol_d": vol, "var95": 1.645 * vol, "cvar95": -pr.cvar(pnl, 0.95),
            "sharpe": pr.sharpe(r), "sortino": pr.sortino(r),
            "max_dd": pr.max_drawdown(nlv * np.cumprod(1 + r)), "names": names, "cov": cov,
            "conc": pr.concentration(expo), "expo": expo}


def what_if(L: Ledger, rets: dict[str, np.ndarray], symbol: str, qty: float) -> dict:
    """Pre-trade impact of buying/selling ``qty`` of ``symbol`` (copy of the ledger; nothing routes)."""
    px = L.holdings[symbol].mark if symbol in L.holdings else SIM_PRICES[symbol]
    mult = MULT.get(symbol, 1.0)
    L2 = copy.deepcopy(L)
    L2.apply_fill(Holding(symbol, ASSET.get(symbol, "equity"), symbol, 0, 0, multiplier=mult), qty, px)
    _, m0 = L.margin()
    _, m1 = L2.margin()
    rv = risk_view(L, rets)
    imp = pr.trade_impact(rv["names"], rv["cov"], rv["expo"], {symbol: qty * px * mult},
                          L.nlv, m0, m1 - m0)
    return {**imp, "price": px, "notional": qty * px * mult, "util_before": L.margin_utilization(),
            "util_after": L2.margin_utilization(), "var_before": 1.645 * imp["vol_before"],
            "var_after": 1.645 * imp["vol_after"]}


# --------------------------------------------------------------------------- chart options
def corr_options(names: list[str], C: np.ndarray) -> dict:
    n = len(names)
    data = [[j, i, round(float(C[i, j]), 2)] for i in range(n) for j in range(n)]
    ax = {"type": "category", "data": names, "axisLabel": {"color": PALETTE.text_secondary},
          "axisLine": {"show": False}, "axisTick": {"show": False}}
    return {"backgroundColor": "transparent", "animation": False,
            "grid": {"left": 44, "right": 10, "top": 6, "bottom": 46},
            "xAxis": ax, "yAxis": {**ax, "inverse": True},
            "visualMap": {"min": -1, "max": 1, "calculable": False, "orient": "horizontal",
                          "left": "center", "bottom": 0, "itemWidth": 10, "itemHeight": 130,
                          "textStyle": {"color": PALETTE.text_muted, "fontSize": 10},
                          "inRange": {"color": [PALETTE.loss_red, PALETTE.bg_input, PALETTE.accent_blue]}},
            "series": [{"type": "heatmap", "data": data,
                        "label": {"show": True, "color": PALETTE.text_primary, "fontSize": 10},
                        "itemStyle": {"borderColor": PALETTE.bg_panel, "borderWidth": 2}}]}


def exposure_options(expo: dict[str, float]) -> dict:
    items = sorted(expo.items(), key=lambda kv: kv[1])
    return {"backgroundColor": "transparent", "animation": False,
            "grid": {"left": 70, "right": 52, "top": 6, "bottom": 22},
            "xAxis": {"type": "value", "axisLabel": {"color": PALETTE.text_secondary, "fontSize": 10},
                      "splitLine": {"lineStyle": {"color": PALETTE.border_subtle}}, "name": "$k delta", "nameLocation": "end",
                      "nameTextStyle": {"color": PALETTE.text_muted, "fontSize": 10}},
            "yAxis": {"type": "category", "data": [k for k, _ in items],
                      "axisLabel": {"color": PALETTE.text_secondary}, "axisTick": {"show": False}},
            "series": [{"type": "bar", "barWidth": 14,
                        "data": [{"value": round(v / 1000, 1),
                                  "itemStyle": {"color": PALETTE.profit_green if v >= 0 else PALETTE.loss_red}}
                                 for _, v in items],
                        "label": {"show": True, "position": "right", "color": PALETTE.text_secondary, "fontSize": 10}}]}


def util_bar(util: float) -> str:
    color = PALETTE.profit_green if util < 0.5 else PALETTE.accent_amber if util < 0.8 else PALETTE.loss_red
    w = max(min(util, 1.0), 0.0) * 100
    return f'<div class="pm-bar-track"><div class="pm-bar-fill" style="width:{w:.0f}%;background:{color}"></div></div>'


# --------------------------------------------------------------------------- page
def build_portfolio_page() -> None:
    app_shell("Portfolio")
    ui.add_head_html(f"<style>{TABLE_CSS}</style>")
    L = build_demo_ledger()
    rets = simulate_returns()
    rng = np.random.default_rng(7)
    state = {"group": "(none)", "dirty": True}
    L.subscribe(lambda _s: state.__setitem__("dirty", True))

    kpis = make_kpis()
    with ui.element("div").classes("pm-cols-2 pm-compact"):
        with panel("Delta exposure by underlying ($k)"):
            expo_chart = ui.echart(exposure_options(exposures_by_underlying(L))).style("height: 210px; width: 100%;")
        with panel("Correlation · 252d simulated returns"):
            names, C = pr.correlation_matrix(rets)
            ui.echart(corr_options(names, C)).style("height: 210px; width: 100%;")
    with ui.element("div").classes("pm-cols-2 pm-compact"):
        with panel("Risk (simulated history on current exposures)"):
            risk_box = ui.html("", sanitize=False)
            conc_box = ui.html("", sanitize=False)
        with panel("Pre-trade what-if (nothing is routed)"):
            with ui.row().classes("w-full gap-2 no-wrap items-end"):
                w_sym = ui.select(sorted(SIM_PRICES), value="QQQ", label="Symbol").props("dense outlined").classes("w-full")
                w_qty = ui.number("Qty (+buy / -sell)", value=100, step=1, format="%d").props("dense outlined").classes("w-full")
            what_box = ui.html("", sanitize=False)
    with panel("Positions"):
        with ui.row().classes("w-full items-center gap-4 pm-compact"):
            grp = ui.select(GROUPS, value="(none)", label="Group by").props("dense outlined").classes("w-44")
            run = ui.switch("Simulate ticks", value=True)
        cols = [{"name": "name", "label": "Position / group", "field": "name", "align": "left"}]
        fmt = ":format"
        num_fmt = "v => (v === '' || v == null) ? '' : Number(v).toLocaleString('en-US', {maximumFractionDigits: 2})"
        for key, label in (("count", "Qty"), ("mark", "Mark"), ("mv", "Market value $"),
                           ("upnl", "Unrealized $"), ("delta_usd", "Delta $")):
            cols.append({"name": key, "label": label, "field": key, "align": "right", fmt: num_fmt})
        table = ui.table(columns=cols, rows=rows_for(L, "(none)"), row_key="name").props("flat dense dark").style(
            "background: transparent; box-shadow: none; font-variant-numeric: tabular-nums;").classes("w-full pm-compact")
        table.add_slot("body-cell-upnl", f'''
            <q-td :props="props" class="text-right"
                  :style="{{color: props.row.upnl > 0 ? '{PALETTE.profit_green}' : props.row.upnl < 0 ? '{PALETTE.loss_red}' : ''}}">
                {{{{ Number(props.row.upnl).toLocaleString('en-US', {{maximumFractionDigits: 2}}) }}}}
            </q-td>''')
    with ui.element("div").classes("pm-cols-2 pm-compact"):
        with panel("Hidden concentration · instruments sharing an underlying"):
            overlap_box = ui.html("", sanitize=False)
        with panel("Strategy threads · simulated wheel history"):
            tcols = [{"name": k, "label": l, "field": k, "align": a} for k, l, a in [
                ("name", "Thread", "left"), ("start", "Start", "left"), ("end", "End", "left"),
                ("basis", "Adj. basis", "right"), ("rolls", "Rolls", "right"),
                ("pnl", "Net P&L $", "right"), ("ann", "Ann. ROC", "right")]]
            ui.table(columns=tcols, rows=thread_rows(demo_fills(), "2026-11-17", {("stock",): 50.0}),
                     row_key="name").props("flat dense dark").style(
                "background: transparent; box-shadow: none; font-variant-numeric: tabular-nums;").classes("w-full pm-compact")

    def stat_rows(rows) -> str:
        body = "".join(f'<tr><td>{a}</td><td class="r"{f" style=color:{c}" if c else ""}>{b}</td></tr>' for a, b, c in rows)
        return f'<table class="pm-tbl"><tbody>{body}</tbody></table>'

    def render_whatif(_=None) -> None:
        try:
            w = what_if(L, rets, w_sym.value, int(w_qty.value or 0))
        except Exception as exc:  # noqa: BLE001
            what_box.set_content(f'<div class="pm-note">Cannot evaluate: {exc}</div>')
            return
        dv = w["vol_after"] - w["vol_before"]
        what_box.set_content(stat_rows([
            ("Trade notional", f"{money_c(w['notional'])} @ {w['price']:,.2f}", None),
            ("Daily σ ($)", f"{money_c(w['vol_before'])} → {money_c(w['vol_after'])}  ({'+' if dv >= 0 else '-'}{money_c(abs(dv))})",
             PALETTE.loss_red if dv > 0 else PALETTE.profit_green),
            ("1-day 95% VaR", f"{money_c(w['var_before'])} → {money_c(w['var_after'])}", None),
            ("Margin cushion", f"{money_c(w['cushion_before'])} → {money_c(w['cushion_after'])}",
             PALETTE.loss_red if w["cushion_after"] < w["cushion_before"] else PALETTE.profit_green),
            ("Margin utilization", f"{w['util_before']:.0%} → {w['util_after']:.0%}",
             PALETTE.loss_red if w["util_after"] > 0.8 else None),
        ]))

    def render() -> None:
        s = L.summary()
        util = s["margin_utilization"]
        kpis.set_content(kpi_html([
            ("Net liquidation", money(s["nlv"])),
            ("Unrealized P&L", money(s["unrealized"]), signed_color(s["unrealized"]), f"realized {money_c(s['realized'])}"),
            ("Beta-wtd exposure", money_c(s["beta_weighted"]), None, "vs primary benchmark"),
            ("Gross / net delta", f"{money_c(s['gross'])} / {money_c(s['net'])}"),
            ("Init / maint margin", f"{money_c(s['init_margin'])} / {money_c(s['maint_margin'])}"),
            ("Excess liquidity", money_c(s["excess_liquidity"]),
             PALETTE.loss_red if s["excess_liquidity"] < 0 else None, "simplified margin model"),
            ("Margin utilization", f"{util:.0%}", PALETTE.loss_red if util > 0.8 else None, util_bar(util)),
        ]))
        rv = risk_view(L, rets)
        risk_box.set_content(kpi_html([
            ("Daily σ", money_c(rv["vol_d"])), ("1d 95% VaR", money_c(rv["var95"]), PALETTE.loss_red),
            ("CVaR 95%", money_c(rv["cvar95"]), PALETTE.loss_red),
            ("Sharpe", f"{rv['sharpe']:.2f}"), ("Sortino", f"{rv['sortino']:.2f}"),
            ("Max drawdown", f"{rv['max_dd']:.1%}", PALETTE.loss_red)], cols=3))
        c = rv["conc"]
        conc_box.set_content(f'<div class="pm-note" style="margin-top:6px">Concentration: top underlying '
                             f'<b>{c["top"]}</b> = {c["top_weight"]:.0%} of gross delta · HHI {c["hhi"]:.2f}</div>')
        expo_chart.options.clear()
        expo_chart.options.update(exposure_options(rv["expo"]))
        expo_chart.update()
        table.rows = rows_for(L, state["group"])
        table.update()
        rows = overlap_rows(L)
        overlap_box.set_content(
            '<table class="pm-tbl"><thead><tr><th>Underlying</th><th>Via</th><th class="r">Net Δ$</th>'
            '<th class="r">Gross Δ$</th><th class="r">Offset</th></tr></thead><tbody>'
            + "".join(f'<tr><td>{r["underlying"]}</td><td>{r["via"]}</td>'
                      f'<td class="r" style="color:{signed_color(r["net"]) or PALETTE.text_primary}">{money_c(r["net"])}</td>'
                      f'<td class="r">{money_c(r["gross"])}</td><td class="r">{r["offset"]:.0%}</td></tr>' for r in rows)
            + "</tbody></table>" if rows else '<div class="pm-note">No instrument overlap.</div>')
        render_whatif()

    def tick() -> None:
        if run.value:
            step_ticks(L, rng)
        if state["dirty"]:           # one re-render per burst, not per event
            state["dirty"] = False
            render()

    grp.on_value_change(lambda _e: state.update(group=grp.value, dirty=True))
    w_sym.on_value_change(render_whatif)
    w_qty.on_value_change(render_whatif)
    render()
    ui.timer(1.0, tick)
