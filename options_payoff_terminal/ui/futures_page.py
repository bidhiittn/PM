"""
ui/futures_page.py
===================
Futures payoff & risk workspace (route: /futures). Thin UI over
``engine.futures``; every number comes from the engine through the pure,
tested ``compute_view``.

Panels: position, scale-in ladder (pyramiding / average-entry), optional
option-on-futures overlay (Black-76), roll / term-structure analyzer, key
levels, and liquidation bands on the chart. Prices/margins are illustrative:
margins are placeholders until the exchange adapter lands.
"""
from __future__ import annotations

import numpy as np
from nicegui import ui

from engine import futures as fut
from ui.shell import app_shell, kpi_html, make_kpis, money, money_c, panel, signed_color
from ui.theme import PALETTE

# Illustrative starting prices per contract (NOT quotes).
DEFAULT_PX = {"ES": 5000.0, "MES": 5000.0, "NQ": 20000.0, "MNQ": 20000.0, "RTY": 2200.0,
              "M2K": 2200.0, "YM": 42000.0, "MYM": 42000.0, "ZN": 110.0, "ZB": 118.0,
              "CL": 70.0, "GC": 2600.0, "MGC": 2600.0}


def _opt_list(option: dict | None, T_years: float | None = None) -> list[dict]:
    if not option or not option.get("qty"):
        return []
    o = dict(kind=option["kind"], strike=float(option["strike"]), qty=int(option["qty"]),
             iv=float(option["iv"]), T=float(option["dte"]) / 365.0 if T_years is None else T_years,
             entry=float(option.get("premium") or 0.0))
    return [o]


def compute_view(
    symbol: str, qty: int, entry: float, mark: float, fee_per_side: float, equity: float,
    stop: float | None = None, target: float | None = None, daily_loss: float | None = None,
    ladder: list[tuple[int, float]] | None = None, option: dict | None = None,
    roll: dict | None = None, rate: float = 0.043, range_pct: float = 0.04, n: int = 241,
) -> dict:
    """All data the page renders (no UI imports needed)."""
    spec = fut.get_spec(symbol)
    base = fut.FuturesPosition(spec, int(qty), float(entry), float(fee_per_side))
    fills = [(int(q), float(p)) for q, p in (ladder or []) if q]
    pos = fut.scale(base, fills) if fills and base.qty else base
    init, maint = pos.margin()
    v: dict = {"spec": spec, "base": base, "position": pos, "scaled": pos is not base and bool(fills),
               "init_margin": init, "maint_margin": maint, "excess_liquidity": equity - maint,
               "unrealized": pos.pnl(mark) if pos.qty else 0.0, "breakeven": pos.breakeven(),
               "leverage": pos.leverage(equity) if pos.qty else 0.0, "liquidation": None,
               "daily_limit_px": None, "bracket": None}
    v["in_margin_call"] = bool(pos.qty) and equity < maint
    if pos.qty and not v["in_margin_call"]:     # below maintenance there is no price to wait for
        v["liquidation"] = pos.liquidation_price(equity, mark)
    if pos.qty:
        if daily_loss:
            v["daily_limit_px"] = pos.drawdown_price(daily_loss)
        if stop and target:
            try:
                v["bracket"] = fut.bracket(pos, stop, target)
            except ValueError:
                pass
    # price grid wide enough for every reference level
    lvls = [x for x in (v["liquidation"], v["daily_limit_px"], stop, target, mark, entry) if x]
    lo, hi = min(min(lvls), entry * (1 - range_pct)), max(max(lvls), entry * (1 + range_pct))
    pad = 0.05 * (hi - lo)
    grid = fut.round_to_tick(np.linspace(lo - pad, hi + pad, n), spec)
    v["grid"] = grid
    v["pnl"] = pos.pnl(grid, include_fees=True) if pos.qty else np.zeros(n)
    v["pnl_base"] = base.pnl(grid, include_fees=True) if base.qty else np.zeros(n)
    fee_rt = 2 * fee_per_side * abs(pos.qty)
    ex, td = _opt_list(option, 0.0), _opt_list(option)
    v["comp_expiry"] = fut.futures_option_composite_pnl(pos, ex, grid, rate) - fee_rt if ex and pos.qty else None
    v["comp_today"] = fut.futures_option_composite_pnl(pos, td, grid, rate) - fee_rt if td and pos.qty else None
    if option and option.get("qty") and not option.get("premium") and pos.qty:
        v["auto_premium"] = float(fut.black76_price(mark, option["strike"], rate, option["iv"],
                                                    option["dte"] / 365.0, option["kind"]))
    # key levels (price, name)
    rows = [("Entry (avg)", pos.entry), ("Mark", mark), ("Breakeven", v["breakeven"])]
    for name, px in (("Stop", stop), ("Target", target), ("Daily-loss limit", v["daily_limit_px"]),
                     ("Margin call", v["liquidation"])):
        if px:
            rows.append((name, px))
    v["levels"] = [(nm, float(px), (px - mark) / spec.tick_size,
                    (px - mark) * pos.qty * spec.multiplier if pos.qty else 0.0) for nm, px in sorted(rows, key=lambda r: r[1])]
    if roll and roll.get("front") and roll.get("back"):
        ra = fut.roll_analysis(spec, roll["front"], roll["back"], roll["days_between"],
                               roll.get("spot") or None, roll.get("r", 0.043), roll.get("q", 0.0),
                               roll.get("days_front"))
        v["roll"] = ra
        v["roll_fees"] = 2 * fee_per_side * abs(pos.qty)
        v["roll_basis_dollars"] = ra.spread_dollars * abs(pos.qty)
    return v


def _chart_options(v: dict, mark: float, stop, target) -> dict:
    x = [float(p) for p in v["grid"]]
    pos = v["position"]
    series = [{
        "name": "Futures P&L (net of fees)", "type": "line", "showSymbol": False, "z": 5,
        "data": list(zip(x, np.round(v["pnl"], 2).tolist())),
        "lineStyle": {"color": PALETTE.profit_green, "width": 2},
    }]
    if v["scaled"]:
        series.append({"name": "Before scaling", "type": "line", "showSymbol": False,
                       "data": list(zip(x, np.round(v["pnl_base"], 2).tolist())),
                       "lineStyle": {"color": PALETTE.text_muted, "width": 1, "type": "dotted"}})
    if v["comp_expiry"] is not None:
        series.append({"name": "With option @ expiry", "type": "line", "showSymbol": False,
                       "data": list(zip(x, np.round(v["comp_expiry"], 2).tolist())),
                       "lineStyle": {"color": PALETTE.accent_violet, "width": 2}})
        series.append({"name": "With option today", "type": "line", "showSymbol": False,
                       "data": list(zip(x, np.round(v["comp_today"], 2).tolist())),
                       "lineStyle": {"color": PALETTE.accent_violet, "width": 1.5, "type": "dashed"}})
    lines = [(pos.entry, "Entry", PALETTE.text_secondary), (mark, "Mark", PALETTE.accent_blue),
             (v["breakeven"], "B/E", PALETTE.accent_violet)]
    if stop:
        lines.append((stop, "Stop", PALETTE.loss_red_dim))
    if target:
        lines.append((target, "Target", PALETTE.profit_green_dim))
    if v["liquidation"]:
        lines.append((v["liquidation"], "Margin call", PALETTE.loss_red))
    series[0]["markLine"] = {"symbol": "none", "silent": True, "data": [
        {"xAxis": float(px), "lineStyle": {"color": col, "type": "dashed", "width": 1},
         "label": {"formatter": f"{nm} {px:,.2f}", "color": col, "position": "end",
                   "fontSize": 10, "offset": [0, 12 * (i % 4)]}}
        for i, (px, nm, col) in enumerate(sorted(lines))]}
    areas = []
    if v["liquidation"] and pos.qty:           # liquidation band, drawn toward the losing side
        edge = x[0] if pos.qty > 0 else x[-1]
        areas.append([{"xAxis": edge, "itemStyle": {"color": "rgba(255,92,92,0.10)"}}, {"xAxis": float(v["liquidation"])}])
        if v["daily_limit_px"]:
            areas.append([{"xAxis": float(v["daily_limit_px"]), "itemStyle": {"color": "rgba(245,185,66,0.08)"}},
                          {"xAxis": float(v["liquidation"])}])
    if areas:
        series[0]["markArea"] = {"silent": True, "data": areas}
    return {
        "backgroundColor": "transparent", "animation": False,
        "legend": {"top": 0, "textStyle": {"color": PALETTE.text_secondary, "fontSize": 11}, "itemHeight": 8,
                   "show": len(series) > 1},
        "grid": {"left": 64, "right": 24, "top": 60, "bottom": 34},
        "tooltip": {"trigger": "axis"},
        "xAxis": {"type": "value", "min": x[0], "max": x[-1], "scale": True,
                  "axisLabel": {"color": PALETTE.text_secondary},
                  "splitLine": {"lineStyle": {"color": PALETTE.border_subtle}}},
        "yAxis": {"type": "value", "axisLabel": {"color": PALETTE.text_secondary},
                  "splitLine": {"lineStyle": {"color": PALETTE.border_subtle}}},
        "series": series,
    }


def _levels_html(v: dict) -> str:
    rows = "".join(
        f'<tr><td>{nm}</td><td class="r">{px:,.2f}</td><td class="r">{tk:+,.0f}</td>'
        f'<td class="r" style="color:{signed_color(d) or PALETTE.text_primary}">{money(d)}</td></tr>'
        for nm, px, tk, d in v["levels"])
    return ('<table class="pm-tbl"><thead><tr><th>Level</th><th class="r">Price</th>'
            '<th class="r">Ticks from mark</th><th class="r">P&amp;L from mark</th></tr></thead>'
            f"<tbody>{rows}</tbody></table>")


TABLE_CSS = f"""
.pm-tbl {{ width: 100%; border-collapse: collapse; font-size: 12px; font-variant-numeric: tabular-nums; }}
.pm-tbl th {{ text-align: left; font-weight: 500; font-size: 10px; letter-spacing: .06em; text-transform: uppercase;
  color: {PALETTE.text_muted}; padding: 3px 8px; border-bottom: 1px solid {PALETTE.border_subtle}; }}
.pm-tbl td {{ padding: 4px 8px; border-bottom: 1px solid {PALETTE.border_subtle}; color: {PALETTE.text_primary}; }}
.pm-tbl .r {{ text-align: right; }}
"""


def build_futures_page() -> None:
    app_shell("Futures")
    ui.add_head_html(f"<style>{TABLE_CSS}</style>")
    num = lambda label, value, **kw: ui.number(label, value=value, **kw).props("dense outlined").classes("w-full")

    with ui.element("div").classes("pm-cols pm-compact"):
        # ------------------------------------------------ left: inputs
        with ui.element("div").classes("pm-stack"):
            with panel("Position"):
                sym = ui.select(sorted(fut.CONTRACTS), value="ES", label="Contract").props("dense outlined").classes("w-full")
                badge = ui.html("", sanitize=False)
                with ui.row().classes("w-full gap-2 no-wrap"):
                    qty = num("Qty (+L / -S)", 1, step=1, format="%d")
                    fee = num("Fee / side $", 2.5, step=0.25)
                with ui.row().classes("w-full gap-2 no-wrap"):
                    entry = num("Entry", 5000.0)
                    mark = num("Mark", 5012.5)
                with ui.row().classes("w-full gap-2 no-wrap"):
                    stop = num("Stop", 4980.0)
                    target = num("Target", 5060.0)
                with ui.row().classes("w-full gap-2 no-wrap"):
                    equity = num("Account equity $", 65000.0, step=1000)
                    dloss = num("Daily loss limit $", 2500.0, step=250)
            with panel("Scale in / out (signed qty @ price)"):
                ladder = []
                for q0, p0 in ((1, 4985.0), (0, 4960.0), (0, 4940.0)):
                    with ui.row().classes("w-full gap-2 no-wrap"):
                        ladder.append((num("Qty", q0, step=1, format="%d"), num("Price", p0)))
                ui.html('<div class="pm-note">+ adds, − reduces. Entry re-averages on adds.</div>', sanitize=False)
            with panel("Option on futures overlay (Black-76)"):
                with ui.row().classes("w-full gap-2 no-wrap"):
                    o_kind = ui.select(["put", "call"], value="put", label="Type").props("dense outlined").classes("w-full")
                    o_qty = num("Qty (+L / -S)", 0, step=1, format="%d")
                with ui.row().classes("w-full gap-2 no-wrap"):
                    o_strike = num("Strike", 4950.0)
                    o_iv = num("IV %", 18.0, step=0.5)
                with ui.row().classes("w-full gap-2 no-wrap"):
                    o_dte = num("DTE", 30, step=1, format="%d")
                    o_prem = num("Premium (0=model)", 0.0)
            with panel("Roll / term structure"):
                with ui.row().classes("w-full gap-2 no-wrap"):
                    r_front = num("Front px", 5012.5)
                    r_back = num("Back px", 5050.0)
                with ui.row().classes("w-full gap-2 no-wrap"):
                    r_gap = num("Days between", 91, step=1, format="%d")
                    r_dfront = num("Front DTE", 30, step=1, format="%d")
                with ui.row().classes("w-full gap-2 no-wrap"):
                    r_spot = num("Spot (0=skip)", 4990.0)
                    r_div = num("Div yld %", 1.3, step=0.1)
        # ------------------------------------------------ right: outputs
        with ui.element("div").classes("pm-stack"):
            kpis = make_kpis()
            with panel("Payoff at expiry / mark (net of round-trip fees)"):
                chart = ui.echart({"series": []}).style("height: 400px; width: 100%;")
            with ui.element("div").classes("pm-cols-2"):
                with panel("Key levels"):
                    levels = ui.html("", sanitize=False)
                with panel("Roll & carry"):
                    roll_out = ui.html("", sanitize=False)
            ui.html('<div class="pm-note">Illustrative prices. Margins are PLACEHOLDERS, not exchange data; '
                    'option fees are not included.</div>', sanitize=False)

    def val(w, default=0.0):
        return default if w.value is None else w.value

    def refresh(_=None) -> None:
        try:
            spec = fut.get_spec(sym.value)
            option = dict(kind=o_kind.value, strike=val(o_strike), qty=int(val(o_qty)), iv=val(o_iv) / 100.0,
                          dte=max(val(o_dte, 1), 1), premium=val(o_prem))
            roll = dict(front=val(r_front), back=val(r_back), days_between=max(val(r_gap, 1), 1),
                        days_front=val(r_dfront), spot=val(r_spot) or None, q=val(r_div) / 100.0)
            v = compute_view(sym.value, int(val(qty)), val(entry), val(mark), val(fee), val(equity),
                             val(stop) or None, val(target) or None, val(dloss) or None,
                             [(int(val(a)), val(b)) for a, b in ladder], option, roll)
        except Exception as exc:  # noqa: BLE001 - keep the page alive on bad input
            ui.notify(f"Invalid input: {exc}", type="warning")
            return
        pos = v["position"]
        badge.set_content(f'<div class="pm-note">{spec.name} · {spec.exchange} · tick {spec.tick_size:g} = '
                          f'${spec.tick_value:,.2f} · ${spec.multiplier:,g}/pt · margins: {spec.margin_source}</div>')
        liq_dist = (abs(val(mark) - v["liquidation"]) if v["liquidation"] else None)
        items = [
            ("Unrealized P&L", money(v["unrealized"], 2), signed_color(v["unrealized"]), f"{pos.qty:+d} @ {pos.entry:,.2f}"),
            ("$ / pt · $ / tick", f"{money_c(abs(pos.dollars_per_point))} · {money_c(abs(pos.dollars_per_tick))}"),
            ("Notional", money_c(pos.notional), None, f"{v['leverage']:.1f}x leverage"),
            ("Init / maint margin", f"{money_c(v['init_margin'])} / {money_c(v['maint_margin'])}"),
            ("Excess liquidity", money_c(v["excess_liquidity"]),
             PALETTE.loss_red if v["excess_liquidity"] < 0 else None,
             "after maintenance" if v["excess_liquidity"] >= 0 else "MARGIN DEFICIT"),
            ("Breakeven (net)", f"{v['breakeven']:,.2f}", None, f"{(v['breakeven'] - pos.entry):+.2f} pts fees"),
        ]
        if v["in_margin_call"]:
            items.append(("Margin status", "IN MARGIN CALL", PALETTE.loss_red,
                          f"equity {money_c(val(equity))} < maint {money_c(v['maint_margin'])}"))
        elif v["liquidation"]:
            items.append(("Margin-call px", f"{v['liquidation']:,.2f}", PALETTE.loss_red,
                          f"{liq_dist:,.1f} pts / {liq_dist / val(mark):.1%} away"))
        if v["bracket"]:
            b = v["bracket"]
            items.append(("Risk : Reward", f"{money_c(b.risk_dollars)} : {money_c(b.reward_dollars)}",
                          None, f"{b.risk_reward:.2f}R"))
        if v.get("auto_premium") is not None:
            items.append(("Option fair value", f"{v['auto_premium']:,.2f} pts", PALETTE.accent_violet,
                          f"{money(v['auto_premium'] * spec.multiplier)} / ctr"))
        kpis.set_content(kpi_html(items))
        chart.options.clear()
        chart.options.update(_chart_options(v, val(mark), val(stop) or None, val(target) or None))
        chart.update()
        levels.set_content(_levels_html(v))
        ra = v.get("roll")
        if ra:
            mis = "" if ra.mispricing is None else (
                f'<tr><td>Fair spread (carry)</td><td class="r">{ra.fair_spread:,.2f}</td></tr>'
                f'<tr><td>Market − fair</td><td class="r" style="color:{signed_color(ra.mispricing) or PALETTE.text_primary}">'
                f'{ra.mispricing:+,.2f} pts</td></tr>')
            roll_out.set_content(
                '<table class="pm-tbl"><tbody>'
                f'<tr><td>Calendar spread (back − front)</td><td class="r">{ra.spread:+,.2f} pts · {money(ra.spread_dollars)}</td></tr>'
                f'<tr><td>Annualized carry</td><td class="r">{ra.annualized_carry:.2%}</td></tr>{mis}'
                f'<tr><td>Basis locked on roll ({abs(pos.qty)} ctr)</td><td class="r">{money(v["roll_basis_dollars"])}</td></tr>'
                f'<tr><td>Roll fees (close + open)</td><td class="r">{money(v["roll_fees"], 2)}</td></tr></tbody></table>')
        else:
            roll_out.set_content('<div class="pm-note">Enter front and back prices.</div>')

    def on_symbol(_=None) -> None:
        spec = fut.get_spec(sym.value)
        px = DEFAULT_PX.get(spec.symbol, 100.0)
        r = lambda x: float(fut.round_to_tick(x, spec))
        for w in (entry, mark, stop, target, r_front, r_back, r_spot, *[b for _, b in ladder]) + (o_strike,):
            w.props(f"step={spec.tick_size}")
        entry.value, mark.value = px, r(px * 1.0025)
        stop.value, target.value = r(px * 0.996), r(px * 1.012)
        r_front.value, r_back.value, r_spot.value = r(px * 1.0025), r(px * 1.01), r(px * 0.998)
        ladder[0][1].value, ladder[1][1].value, ladder[2][1].value, o_strike.value = r(px * 0.997), r(px * 0.992), r(px * 0.988), r(px * 0.99)
        refresh()

    sym.on_value_change(on_symbol)
    for w in (qty, fee, entry, mark, stop, target, equity, dloss, o_kind, o_qty, o_strike, o_iv, o_dte, o_prem,
              r_front, r_back, r_gap, r_dfront, r_spot, r_div, *[w for pair in ladder for w in pair]):
        w.on_value_change(refresh)
    refresh()
