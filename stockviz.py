"""
stockviz.py — the Stores charts, drawn as inline SVG.  A LEAF: imports nothing
from the app (7 December 2026, demo branch).

Why inline SVG and not a chart library: the app has no /static and loads no
script from anywhere (CLAUDE.md), so a chart is markup like the rest of the
page. Every bar and point carries an SVG <title>, which the browser shows as a
hover tooltip, so the exact figure is one hover away without any script.

Every function takes plain numbers and strings and returns an HTML string.
Every label is escaped here, so the caller passes raw text. Nothing returned
contains a brace the caller's f-string could misread: the caller interpolates
the returned string as a value, it is never part of the template itself.
"""
import html

# One colour per movement kind, used by every chart and legend on the Stores pages.
KIND_COLOUR = {
    "inward": "#16a34a",    # received into the store
    "issue": "#2563eb",     # store -> project site
    "return": "#7c3aed",    # site -> store
    "consume": "#d97706",   # used at site
    "reversal": "#94a3b8",  # a correction
}
NAVY = "#1f3b63"
GRID = "#e5e7eb"
AXIS_TEXT = "#6b7280"
RED, AMBER, GREEN = "#dc2626", "#d97706", "#16a34a"

VIZ_STYLES = """
<style>
  .viz-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
              gap: 1rem; margin-bottom: 1.2rem; }
  .viz-card { background: #fff; border: 1px solid var(--border); border-radius: var(--radius);
              padding: .9rem 1.1rem 1rem; min-width: 0; }
  .viz-card.wide { grid-column: 1 / -1; }
  @media (max-width: 700px) {
    .viz-card.wide { overflow-x: auto; }
    .viz-card.wide svg { min-width: 620px; }
  }
  .viz-hd { display: flex; justify-content: space-between; align-items: baseline; gap: .8rem;
            flex-wrap: wrap; margin-bottom: .55rem; }
  .viz-hd h3 { margin: 0; font-size: .82rem; font-weight: 700; text-transform: uppercase;
               letter-spacing: .05em; color: var(--navy); }
  .viz-hd .viz-note { font-size: .76rem; color: var(--muted); }
  .viz-card svg { width: 100%; height: auto; display: block; overflow: visible; }
  .viz-card svg text { font-family: inherit; }
  .viz-legend { display: flex; flex-wrap: wrap; gap: .35rem 1rem; margin-top: .55rem;
                font-size: .76rem; color: var(--muted); }
  .viz-legend i { display: inline-block; width: .7rem; height: .7rem; border-radius: 2px;
                  margin-right: .35rem; vertical-align: -1px; }
  .viz-legend b { color: var(--navy); font-weight: 700; margin-left: .25rem; }
  .viz-empty { font-size: .85rem; color: var(--muted); padding: 1.6rem 0; text-align: center; }
  .viz-donut { display: flex; align-items: center; gap: 1.1rem; flex-wrap: wrap; }
  .viz-donut svg { width: 170px; flex: 0 0 170px; }
  .viz-donut .viz-legend { flex-direction: column; margin-top: 0; flex: 1 1 140px; }
  .viz-kinds { display: grid; grid-template-columns: repeat(auto-fill, minmax(165px, 1fr));
               gap: .7rem; margin-bottom: 1rem; }
  .viz-kind { background: #fff; border: 1px solid var(--border); border-left-width: 4px;
              border-radius: var(--radius); padding: .65rem .9rem; }
  .viz-kind .lbl { font-size: .7rem; font-weight: 700; text-transform: uppercase;
                   letter-spacing: .05em; color: var(--muted); }
  .viz-kind .val { font-size: 1.25rem; font-weight: 700; color: var(--navy); margin-top: .1rem; }
  .viz-kind .sub { font-size: .76rem; color: var(--muted); }
</style>
"""


def _e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def compact_inr(v: float) -> str:
    """Rs figures short enough for an axis: 1.2Cr, 4.5L, 12K, 900."""
    v = float(v or 0)
    sign = "-" if v < 0 else ""
    a = abs(v)
    if a >= 1e7:
        s = f"{a / 1e7:.1f}Cr"
    elif a >= 1e5:
        s = f"{a / 1e5:.1f}L"
    elif a >= 1e3:
        s = f"{a / 1e3:.0f}K"
    else:
        s = f"{a:.0f}"
    return sign + "₹" + s.replace(".0Cr", "Cr").replace(".0L", "L")


def compact_num(v: float) -> str:
    v = float(v or 0)
    if abs(v) >= 1e5:
        return f"{v / 1e5:.1f}L"
    if abs(v) >= 1e3:
        return f"{v / 1e3:.1f}K".replace(".0K", "K")
    return f"{v:.0f}" if abs(v - round(v)) < 1e-9 else f"{v:.1f}"


def short_day(iso: str) -> str:
    """'2026-12-07' -> '07 Dec'."""
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    try:
        y, m, d = iso.split("-")
        return f"{d} {months[int(m) - 1]}"
    except (ValueError, IndexError):
        return iso


def _nice_max(v: float) -> float:
    """Round an axis top up to 1, 2, 2.5 or 5 x a power of ten."""
    if v <= 0:
        return 1.0
    import math
    p = 10 ** math.floor(math.log10(v))
    for f in (1, 1.2, 1.6, 2, 2.4, 3.2, 4, 6, 8, 10):
        if v <= f * p:
            return f * p
    return 10 * p


def card(title: str, body: str, note: str = "", wide: bool = False) -> str:
    return (f'<div class="viz-card{" wide" if wide else ""}"><div class="viz-hd"><h3>{_e(title)}</h3>'
            + (f'<span class="viz-note">{_e(note)}</span>' if note else "")
            + f'</div>{body}</div>')


def legend(items) -> str:
    """items: [(label, colour, figure-or-"")]."""
    return '<div class="viz-legend">' + "".join(
        f'<span><i style="background:{c}"></i>{_e(lbl)}' + (f'<b>{_e(fig)}</b>' if fig else "") + '</span>'
        for lbl, c, fig in items) + '</div>'


def empty(msg: str) -> str:
    return f'<div class="viz-empty">{_e(msg)}</div>'


# =============================================================================
# BARS BY DAY — grouped or stacked
# =============================================================================
def bars_by_day(days, series, stacked=False, fmt=compact_inr, tip_fmt=None,
                width=760, height=230, empty_msg="Nothing to show for this period."):
    """
    days:   ["YYYY-MM-DD", ...] oldest first.
    series: [(label, colour, [value per day])].
    """
    tip_fmt = tip_fmt or fmt
    if not days or not any(abs(v) > 1e-9 for _l, _c, vals in series for v in vals):
        return empty(empty_msg)
    left, right, top, bottom = 52, 8, 10, 26
    pw, ph = width - left - right, height - top - bottom
    n = len(days)
    if stacked:
        top_v = max(sum(max(0.0, s[2][i]) for s in series) for i in range(n))
    else:
        top_v = max(max(0.0, v) for _l, _c, vals in series for v in vals)
    ymax = _nice_max(top_v)
    slot = pw / n
    out = [f'<svg viewBox="0 0 {width} {height}" role="img" xmlns="http://www.w3.org/2000/svg">']
    for k in range(5):
        y = top + ph - ph * k / 4
        out.append(f'<line x1="{left}" x2="{width - right}" y1="{y:.1f}" y2="{y:.1f}" stroke="{GRID}"/>')
        out.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" font-size="11" '
                   f'fill="{AXIS_TEXT}">{_e(fmt(ymax * k / 4))}</text>')
    step = max(1, round(n / 8))
    for i, d in enumerate(days):
        x0 = left + slot * i
        if stacked:
            bw = max(1.5, slot * 0.68)
            bx = x0 + (slot - bw) / 2
            acc = 0.0
            for lbl, col, vals in series:
                v = max(0.0, vals[i])
                if v <= 1e-9:
                    continue
                h = ph * v / ymax
                y = top + ph - ph * (acc + v) / ymax
                out.append(f'<rect x="{bx:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{max(h, .8):.1f}" '
                           f'fill="{col}"><title>{_e(short_day(d))}: {_e(lbl)} {_e(tip_fmt(v))}</title></rect>')
                acc += v
        else:
            k = len(series)
            group = slot * 0.78
            bw = max(1.2, group / k)
            gx = x0 + (slot - group) / 2
            for j, (lbl, col, vals) in enumerate(series):
                v = max(0.0, vals[i])
                if v <= 1e-9:
                    continue
                h = ph * v / ymax
                out.append(f'<rect x="{gx + j * bw:.1f}" y="{top + ph - h:.1f}" width="{bw * .92:.1f}" '
                           f'height="{max(h, .8):.1f}" rx="1" fill="{col}">'
                           f'<title>{_e(short_day(d))}: {_e(lbl)} {_e(tip_fmt(v))}</title></rect>')
        if i % step == 0 or i == n - 1:
            if i == n - 1 or (n - 1 - i) >= step * 0.6:
                out.append(f'<text x="{x0 + slot / 2:.1f}" y="{height - 8}" text-anchor="middle" '
                           f'font-size="11" fill="{AXIS_TEXT}">{_e(short_day(d))}</text>')
    out.append(f'<line x1="{left}" x2="{width - right}" y1="{top + ph}" y2="{top + ph}" stroke="#cbd5e1"/>')
    out.append('</svg>')
    return "".join(out) + legend([(lbl, col, fmt(sum(vals))) for lbl, col, vals in series])


# =============================================================================
# HORIZONTAL BARS — one row per material / project
# =============================================================================
def hbars(rows, width=360, label_w=128, row_h=25, max_value=None, marker=None,
          empty_msg="Nothing to show yet."):
    """
    rows:   [{"label", "value", "colour", "text" (shown at the bar end), "tip", "href"?}]
    marker: (value, caption) — a dashed guide line, e.g. a 7-day cover threshold.
    """
    if not rows:
        return empty(empty_msg)
    top_v = max_value or max([r["value"] for r in rows] + [marker[0] if marker else 0]) or 1.0
    val_w = 58
    cut = max(8, int(label_w / 6.2))
    bar_x, bar_w = label_w + 8, width - label_w - 8 - val_w
    top = 16 if marker else 4
    height = top + row_h * len(rows) + 4
    out = [f'<svg viewBox="0 0 {width} {height}" role="img" xmlns="http://www.w3.org/2000/svg">']
    for i, r in enumerate(rows):
        y = top + i * row_h
        lbl = r["label"] if len(r["label"]) <= cut else r["label"][:cut - 1].rstrip() + "\u2026"
        v = max(0.0, min(r["value"], top_v))
        w = bar_w * v / top_v
        out.append(f'<text x="0" y="{y + row_h / 2 + 4:.1f}" font-size="11" fill="#334155">{_e(lbl)}'
                   f'<title>{_e(r["label"])}</title></text>')
        out.append(f'<rect x="{bar_x}" y="{y + 5}" width="{bar_w}" height="{row_h - 10}" rx="3" fill="#f1f5f9"/>')
        bar = (f'<rect x="{bar_x}" y="{y + 5}" width="{max(w, 2):.1f}" height="{row_h - 10}" rx="3" '
               f'fill="{r.get("colour") or NAVY}"><title>{_e(r.get("tip") or r["label"])}</title></rect>')
        if r.get("href"):
            bar = f'<a href="{_e(r["href"])}">{bar}</a>'
        out.append(bar)
        out.append(f'<text x="{bar_x + bar_w + 6}" y="{y + row_h / 2 + 4:.1f}" font-size="11" '
                   f'font-weight="600" fill="#1e293b">{_e(r.get("text", ""))}</text>')
    if marker:
        mx = bar_x + bar_w * min(marker[0], top_v) / top_v
        out.append(f'<line x1="{mx:.1f}" x2="{mx:.1f}" y1="{top - 2}" y2="{height - 2}" stroke="{RED}" '
                   f'stroke-dasharray="4 3" stroke-width="1.2"/>')
        out.append(f'<text x="{mx:.1f}" y="10" text-anchor="middle" font-size="10" fill="{RED}">'
                   f'{_e(marker[1])}</text>')
    out.append('</svg>')
    return "".join(out)


# =============================================================================
# DONUT — a whole split into parts
# =============================================================================
def donut(parts, centre_value: str, centre_label: str, fmt=compact_inr,
          empty_msg="Nothing to show yet."):
    """parts: [(label, colour, value)]."""
    total = sum(max(0.0, v) for _l, _c, v in parts)
    if total <= 1e-9:
        return empty(empty_msg)
    import math
    r, sw, c = 62, 22, 2 * math.pi * 62
    out = ['<svg viewBox="0 0 170 170" role="img" xmlns="http://www.w3.org/2000/svg">',
           f'<circle cx="85" cy="85" r="{r}" fill="none" stroke="#f1f5f9" stroke-width="{sw}"/>']
    off = 0.0
    for lbl, col, v in parts:
        v = max(0.0, v)
        if v <= 1e-9:
            continue
        seg = c * v / total
        out.append(f'<circle cx="85" cy="85" r="{r}" fill="none" stroke="{col}" stroke-width="{sw}" '
                   f'stroke-dasharray="{seg:.2f} {c - seg:.2f}" stroke-dashoffset="{-off:.2f}" '
                   f'transform="rotate(-90 85 85)"><title>{_e(lbl)}: {_e(fmt(v))} '
                   f'({v / total * 100:.0f}%)</title></circle>')
        off += seg
    out.append(f'<text x="85" y="84" text-anchor="middle" font-size="17" font-weight="700" fill="#1e293b">'
               f'{_e(centre_value)}</text>')
    out.append(f'<text x="85" y="101" text-anchor="middle" font-size="10" fill="{AXIS_TEXT}">'
               f'{_e(centre_label)}</text></svg>')
    leg = legend([(lbl, col, f"{fmt(v)} · {max(0.0, v) / total * 100:.0f}%") for lbl, col, v in parts
                  if v > 1e-9])
    return f'<div class="viz-donut">{"".join(out)}{leg}</div>'


# =============================================================================
# LINE — a running balance over days
# =============================================================================
def line_by_day(days, values, colour=NAVY, unit="", guide=None, width=760, height=220,
                empty_msg="No movements in this range."):
    """
    days/values: one closing figure per day, oldest first.
    guide:       (value, caption) — a dashed horizontal line, e.g. the reorder level.
    """
    if not days:
        return empty(empty_msg)
    left, right, top, bottom = 52, 10, 12, 26
    pw, ph = width - left - right, height - top - bottom
    vmax = max(values + [guide[0] if guide else 0])
    vmin = min(0.0, min(values))
    ymax = _nice_max(vmax - vmin) + vmin if vmax > vmin else 1.0
    span = (ymax - vmin) or 1.0
    n = len(days)

    def X(i):
        return left + (pw * i / (n - 1) if n > 1 else pw / 2)

    def Y(v):
        return top + ph - ph * (v - vmin) / span

    out = [f'<svg viewBox="0 0 {width} {height}" role="img" xmlns="http://www.w3.org/2000/svg">']
    for k in range(5):
        v = vmin + span * k / 4
        y = Y(v)
        out.append(f'<line x1="{left}" x2="{width - right}" y1="{y:.1f}" y2="{y:.1f}" stroke="{GRID}"/>')
        out.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" font-size="11" '
                   f'fill="{AXIS_TEXT}">{_e(compact_num(v))}</text>')
    pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(values))
    area = f"{X(0):.1f},{Y(vmin):.1f} {pts} {X(n - 1):.1f},{Y(vmin):.1f}"
    out.append(f'<polygon points="{area}" fill="{colour}" fill-opacity=".10"/>')
    out.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" stroke-width="2.2" '
               f'stroke-linejoin="round" stroke-linecap="round"/>')
    if guide:
        gy = Y(guide[0])
        out.append(f'<line x1="{left}" x2="{width - right}" y1="{gy:.1f}" y2="{gy:.1f}" stroke="{RED}" '
                   f'stroke-dasharray="5 4" stroke-width="1.2"/>')
        out.append(f'<text x="{width - right}" y="{gy - 5:.1f}" text-anchor="end" font-size="10" '
                   f'fill="{RED}">{_e(guide[1])}</text>')
    for i, (d, v) in enumerate(zip(days, values)):
        out.append(f'<circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="{2.6 if n <= 90 else 1.4}" fill="{colour}">'
                   f'<title>{_e(short_day(d))}: {_e(compact_num(v))} {_e(unit)}</title></circle>')
    step = max(1, round(n / 8))
    for i, d in enumerate(days):
        if i % step == 0 or i == n - 1:
            if i == n - 1 or (n - 1 - i) >= step * 0.6:
                out.append(f'<text x="{X(i):.1f}" y="{height - 8}" text-anchor="middle" font-size="11" '
                           f'fill="{AXIS_TEXT}">{_e(short_day(d))}</text>')
    out.append('</svg>')
    return "".join(out)


def cover_colour(days) -> str:
    """Days of cover -> red under a week, amber under two, green otherwise."""
    if days is None:
        return "#94a3b8"
    if days < 7:
        return RED
    if days < 15:
        return AMBER
    return GREEN
