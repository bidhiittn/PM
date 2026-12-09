"""
ui/shell.py
============
Shared application chrome + compact building blocks used by every page, so
the app reads as one terminal instead of separate widgets:

* ``app_shell(active)``  - slim header: brand, nav tabs, data-source badge,
  market-session indicator and live ET clock.
* ``kpi_grid`` / ``render_kpis`` - dense, tabular-number metric tiles.
* ``panel`` - titled panel container.

Data-source badge states (``SOURCES``) are what the live adapters will
switch between; today every page reports SIMULATED, truthfully.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone

from nicegui import ui

from engine.market_clock import session_state
from ui.theme import FONT_FAMILY_MONO, GLOBAL_CSS, PALETTE

NAV = [("Options", "/"), ("Futures", "/futures"), ("Portfolio", "/portfolio")]

# source -> (label, color, tooltip)
SOURCES = {
    "simulated": ("SIMULATED", PALETTE.accent_amber, "Locally generated data, not market quotes"),
    "live": ("LIVE", PALETTE.profit_green, "Streaming quotes"),
    "delayed": ("DELAYED", PALETTE.accent_amber, "Delayed quotes"),
    "cached": ("CACHED", PALETTE.text_secondary, "Last known values (upstream unavailable)"),
    "model": ("MODEL", PALETTE.accent_violet, "Theoretical model-derived value"),
}
SESSION_COLORS = {"REGULAR": PALETTE.profit_green, "PRE": PALETTE.accent_amber,
                  "AFTER": PALETTE.accent_amber, "CLOSED": PALETTE.text_muted}

SHELL_CSS = f"""
.nicegui-content {{ padding: 10px 14px !important; gap: 10px !important; max-width: 1760px; margin: 0 auto; }}
.pm-bar {{ position: sticky; top: 0; z-index: 50; width: 100%; display: flex; align-items: center; gap: 18px;
  height: 42px; padding: 0 14px; background: {PALETTE.bg_panel}; border-bottom: 1px solid {PALETTE.border_subtle}; }}
.pm-brand {{ font-weight: 700; letter-spacing: .08em; font-size: 13px; color: {PALETTE.text_primary}; }}
.pm-brand b {{ color: {PALETTE.accent_blue}; }}
.pm-tab {{ color: {PALETTE.text_secondary}; text-decoration: none; font-size: 13px; padding: 12px 2px;
  border-bottom: 2px solid transparent; }}
.pm-tab:hover {{ color: {PALETTE.text_primary}; }}
.pm-tab-active {{ color: {PALETTE.text_primary}; border-bottom-color: {PALETTE.accent_blue}; }}
.pm-spacer {{ flex: 1; }}
.pm-chip {{ display: inline-flex; align-items: center; gap: 6px; font-size: 11px; letter-spacing: .04em;
  padding: 2px 9px; border-radius: 999px; border: 1px solid {PALETTE.border_strong}; color: {PALETTE.text_secondary}; }}
.pm-dot {{ width: 7px; height: 7px; border-radius: 50%; display: inline-block; }}
.pm-clock {{ font-family: {FONT_FAMILY_MONO}; font-size: 12px; color: {PALETTE.text_secondary}; min-width: 96px; text-align: right; }}
.pm-kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(124px, 1fr)); gap: 8px; width: 100%; }}
.pm-kpi {{ background: {PALETTE.bg_panel}; border: 1px solid {PALETTE.border_subtle}; border-radius: 8px; padding: 7px 10px; }}
.pm-kpi-l {{ font-size: 10px; letter-spacing: .06em; text-transform: uppercase; color: {PALETTE.text_muted}; }}
.pm-kpi-v {{ font-family: {FONT_FAMILY_MONO}; font-size: 15px; font-weight: 600; font-variant-numeric: tabular-nums;
  color: {PALETTE.text_primary}; line-height: 1.35; white-space: nowrap; }}
.pm-kpi-h {{ font-size: 10px; color: {PALETTE.text_muted}; }}
.pm-panel {{ background: {PALETTE.bg_panel}; border: 1px solid {PALETTE.border_subtle}; border-radius: 8px; padding: 10px 12px; width: 100%; }}
.pm-title {{ font-size: 10px; letter-spacing: .08em; text-transform: uppercase; color: {PALETTE.text_muted}; margin-bottom: 6px; }}
.pm-cols {{ overflow-x: clip; display: grid; gap: 10px; width: 100%; grid-template-columns: 300px minmax(0, 1fr); align-items: start; }}
.pm-cols-2 {{ overflow-x: clip; display: grid; gap: 10px; width: 100%; grid-template-columns: repeat(2, minmax(0, 1fr)); }}
@media (max-width: 1000px) {{ .pm-cols, .pm-cols-2 {{ grid-template-columns: minmax(0, 1fr); }} }}
@media (max-width: 1000px) {{ .pm-cols > .pm-stack:nth-child(2) {{ order: -1; }} }}
.pm-stack {{ display: flex; flex-direction: column; gap: 10px; min-width: 0; }}
.pm-note {{ font-size: 11px; color: {PALETTE.text_muted}; }}
.pm-bar-track {{ height: 6px; border-radius: 3px; background: {PALETTE.bg_input}; overflow: hidden; }}
.pm-bar-fill {{ height: 100%; border-radius: 3px; }}
/* options page: tighter panels + one flowing metric grid (tile rows flattened with display:contents) */
.opt-panel {{ padding: 8px 14px; }}
.opt-stat-tile {{ padding: 5px 10px; }}
.opt-stat-label {{ font-size: 10px; letter-spacing: .05em; }}
.opt-stat-value {{ font-size: 16px; }}
.pm-hdr {{ display: grid !important; gap: 8px !important; grid-template-columns: repeat(6, minmax(0, 1fr)); }}
.pm-hdr > .opt-panel {{ grid-column: 1 / -1; padding: 8px 14px; }}
.pm-hdr > .nicegui-row:not(.opt-panel) {{ display: contents; }}
@media (min-width: 1700px) {{ .pm-hdr {{ grid-template-columns: repeat(12, minmax(0, 1fr)); }} }}
@media (max-width: 900px) {{ .pm-hdr {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }} }}
.pm-compact .q-field--dense .q-field__control {{ height: 36px; }}
.pm-compact .q-field__label {{ font-size: 12px; }}
.pm-compact .q-field--outlined .q-field__control:before {{ border-color: {PALETTE.border_strong}; }}
.pm-compact .q-field--outlined:hover .q-field__control:before {{ border-color: {PALETTE.text_muted}; }}
.pm-compact .q-field--outlined.q-field--focused .q-field__control:after {{ border-color: {PALETTE.accent_blue}; border-width: 1px; }}
.pm-compact .q-field__native, .pm-compact .q-field__input {{ font-family: {FONT_FAMILY_MONO}; font-size: 13px; }}
.pm-compact .q-table th, .pm-compact .q-table td {{ padding: 3px 8px; font-size: 12px; }}
.pm-compact .q-table tbody td {{ height: 28px; }}
"""


def chip_html(label: str, color: str, tip: str = "") -> str:
    return (f'<span class="pm-chip" title="{tip}"><span class="pm-dot" style="background:{color}"></span>'
            f'{label}</span>')


def app_shell(active: str, source: str = "simulated") -> None:
    """Render the header bar. Call first inside a page function."""
    ui.add_head_html(f"<style>{GLOBAL_CSS}{SHELL_CSS}</style>")
    label, color, tip = SOURCES[source]
    with ui.element("div").classes("pm-bar"):
        ui.html('<span class="pm-brand"><b>PM</b> TERMINAL</span>', sanitize=False)
        for name, href in NAV:
            ui.link(name, href).classes("pm-tab" + (" pm-tab-active" if name == active else ""))
        ui.element("div").classes("pm-spacer")
        ui.html(chip_html(label, color, tip), sanitize=False)
        session_html = ui.html("", sanitize=False)
        clock = ui.label("").classes("pm-clock")

    last = {"state": None}

    def tick() -> None:
        s = session_state(datetime.now(timezone.utc))
        if s.state != last["state"]:
            last["state"] = s.state
            tip_txt = f"US equities: {s.label}" + (f" ({s.reason})" if s.reason else "")
            session_html.set_content(chip_html(s.label.upper(), SESSION_COLORS[s.state], tip_txt))
        clock.set_text(s.et_time.strftime("%H:%M:%S ET"))

    tick()
    ui.timer(1.0, tick)


def kpi_html(items, cols: int | None = None) -> str:
    """items: iterable of (label, value, color|None, hint|None) -> grid HTML.
    ``cols`` pins the column count (else auto-fit)."""
    style = f' style="grid-template-columns: repeat({cols}, minmax(0, 1fr))"' if cols else ""
    out = [f'<div class="pm-kpis"{style}>']
    for it in items:
        label, value, color, hint = (tuple(it) + (None, None))[:4]
        style = f' style="color:{color}"' if color else ""
        h = f'<div class="pm-kpi-h">{hint}</div>' if hint else ""
        out.append(f'<div class="pm-kpi"><div class="pm-kpi-l">{label}</div>'
                   f'<div class="pm-kpi-v"{style}>{value}</div>{h}</div>')
    out.append("</div>")
    return "".join(out)


def make_kpis() -> ui.html:
    """Create a KPI strip; update with ``strip.set_content(kpi_html(items))``."""
    return ui.html("", sanitize=False).classes("w-full")


@contextmanager
def panel(title: str = "", classes: str = ""):
    with ui.element("div").classes(f"pm-panel {classes}"):
        if title:
            ui.html(f'<div class="pm-title">{title}</div>', sanitize=False)
        yield


def money(x: float, decimals: int = 0) -> str:
    return f"{'-' if x < 0 else ''}${abs(x):,.{decimals}f}"


def money_c(x: float) -> str:
    """Compact money for tight tiles: $88k, $1.2M, $950 (no needless decimals)."""
    a = abs(x)
    sign = "-" if x < 0 else ""
    if a >= 1e6:
        return f"{sign}${a / 1e6:.2f}M"
    if a >= 1e4:
        return f"{sign}${a / 1e3:.0f}k"
    if a >= 1e3:
        return f"{sign}${a:,.0f}"
    return f"{sign}${a:,.0f}" if a == int(a) else f"{sign}${a:,.2f}"


def signed_color(x: float) -> str | None:
    return PALETTE.profit_green if x > 0 else PALETTE.loss_red if x < 0 else None
