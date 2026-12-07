"""
stock.py — Stores: daily material tracking (5 December 2026)
=============================================================
What was received into the main store, what went to which project, what each
project used, what came back, what is left, and when to restock.

Three collections, each its own (CLIENT_CHANGES.md §1.3's rule: one record
accumulates many of the other, so neither is a list on the other):

``stock_items``    the MATERIAL MASTER. Code, name, category, unit, HSN and a
                   reorder level on store stock. Optionally created FROM a spec
                   library variant, whose name, unit and HSN are COPIED, never
                   referenced — the BOQ line's rule (ABOUT.md §3, Specification
                   property 5). Why a new master and not the spec library or
                   the product catalogue: ABOUT.md §2p.
``stock_moves``    every movement, append-only. inward, issue, return, consume
                   and reversal. **Never edited and never deleted**: a mistake
                   is corrected by a reversal entry, which points at the entry
                   it cancels (`reverses`). The original is not touched; "is
                   this reversed?" is answered by looking for its reversal.
``boq_item_maps``  per BOQ record, {line_id: item_id} — the manual mapping that
                   lets a BOQ's planned quantity be compared with what was
                   issued and consumed. BOQ lines are free text and carry no
                   spec id, so nothing is matched automatically.

Balances and costs are never stored: `stockcalc.py` replays the movements.
Locations are the main store and each project (`stockcalc.STORE_LOC`,
`stockcalc.proj_loc()`).

Every screen here is gated by `auth.ROUTE_PERMISSIONS` like any other route;
the `stock.*` permissions are in the "Stores" group.
"""

import datetime
import json
import uuid

from flask import Blueprint, Response, redirect, request, url_for

import branding as B
import pipeline as P
import stockcalc as SC
import stockviz as V
import xlsxwrite
from store import STORE
from chrome import BASE_STYLES, ICONS, _nav
from dashboard import REGISTER_STYLES, inr
from quotation import QUOTATION_STYLES

stock_bp = Blueprint("stock", __name__, url_prefix="/stock")

ITEMS, MOVES, MAPS = "stock_items", "stock_moves", "boq_item_maps"

# Business rules that might change, as constants (ABOUT.md §9).
CATEGORIES = ["Modules", "Inverters", "Mounting structure", "DC cable", "AC cable",
              "Connectors", "Earthing and protection", "Distribution boxes",
              "Conduits and trays", "Fasteners and consumables", "Other"]
UNITS = ["Nos", "Mtr", "Set", "kg", "Pair", "Box", "Roll", "Length", "Lot"]
KIND_LABEL = {"inward": "Received", "issue": "Issued to project", "return": "Returned to store",
              "consume": "Consumed at site", "reversal": "Reversal"}
# How many days of issues the "days of store cover" figure averages over.
COVER_WINDOW_DAYS = 30
MAX_UPLOAD_ROWS = 500
UPLOAD_COLUMNS = ["Item code", "Quantity", "Rate", "Supplier", "Date", "Reference doc no", "Remarks"]


# =============================================================================
# SMALL HELPERS
# =============================================================================
def _esc(v) -> str:
    return P.esc(str(v if v is not None else ""))


def _today() -> str:
    return datetime.date.today().isoformat()


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _q(v) -> str:
    """A quantity: up to three decimals, trailing zeros dropped, Indian grouping."""
    v = float(v or 0)
    whole = inr(int(v)) if abs(v) >= 1000 else str(int(v))
    frac = f"{abs(v) % 1:.3f}"[1:].rstrip("0").rstrip(".")
    if v < 0 and whole[0] != "-":
        whole = "-" + whole
    return whole + frac


def _money(v) -> str:
    return f"&#8377;&nbsp;{inr(v)}"


def _num(raw):
    """A posted number, or None when it is blank or not a number."""
    s = str(raw if raw is not None else "").replace(",", "").strip()
    if not s:
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return n if n == n and abs(n) != float("inf") else None


def _valid_date(s: str) -> bool:
    try:
        datetime.date.fromisoformat(str(s or "")[:10])
        return len(str(s)) == 10
    except ValueError:
        return False


def items() -> dict:
    return STORE.setdefault(ITEMS, {})


def moves() -> list:
    return list(STORE.setdefault(MOVES, {}).values())


def maps() -> dict:
    return STORE.setdefault(MAPS, {})


def projects() -> dict:
    return STORE.get("projects") or {}


def _project_name(pid: str) -> str:
    return (projects().get(pid) or {}).get("name") or "Unknown project"


def _loc_label(loc: str) -> str:
    return "Main store" if loc == SC.STORE_LOC else _project_name(SC.project_of(loc))


def _user():
    import auth
    return auth.current_user() or {}


def _can(endpoint: str) -> bool:
    import auth
    return auth.can_reach(endpoint)


def _flash() -> str:
    msg = (request.args.get("msg") or "").strip()
    if not msg:
        return ""
    kind = "success" if request.args.get("type") == "success" else "error"
    return f'<div class="alert alert-{kind}">{_esc(msg)}</div>'


def _alert(msg: str) -> str:
    return f'<div class="alert alert-error">{msg}</div>' if msg else ""


def _sorted_items(active_only=True) -> list:
    return sorted((i for i in items().values() if i.get("active", True) or not active_only),
                  key=lambda i: (i.get("category") or "", i.get("code") or ""))


def _sorted_projects() -> list:
    return sorted(projects().items(), key=lambda kv: kv[1].get("name") or "")


# =============================================================================
# STYLES AND SHELL
# =============================================================================
STOCK_STYLES = """
<style>
  .reg-table td.st-name { min-width: 18rem; }
  .st-tiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
              gap: .9rem; margin-bottom: 1.2rem; }
  .st-tile { background: #fff; border: 1px solid var(--border); border-radius: var(--radius);
             padding: .9rem 1.1rem; }
  .st-tile .lbl { font-size: .72rem; font-weight: 700; text-transform: uppercase;
                  letter-spacing: .05em; color: var(--muted); }
  .st-tile .val { font-size: 1.45rem; font-weight: 700; color: var(--navy); margin-top: .2rem; }
  .st-tile .sub { font-size: .78rem; color: var(--muted); margin-top: .15rem; }
  .st-tile.warn { border-color: #d97706; }
  .st-tile.warn .val { color: #b45309; }
  .st-acts { display: flex; gap: .6rem; flex-wrap: wrap; margin-bottom: 1.2rem; }
  .st-chip { display: inline-block; font-size: .72rem; font-weight: 700; padding: .15rem .55rem;
             border-radius: 999px; white-space: nowrap; }
  .st-low  { background: #fef3c7; color: #92400e; }
  .st-ok   { background: #dcfce7; color: #166534; }
  .st-over { background: #fee2e2; color: #991b1b; }
  .st-none { background: var(--surface); color: var(--muted); }
  .st-rev  { color: var(--muted); text-decoration: line-through; }
  .st-filter { display: flex; gap: .8rem; align-items: flex-end; flex-wrap: wrap; }
  .st-filter .form-group { margin-bottom: 0; }
  .st-hint { font-size: .8rem; color: var(--muted); margin-top: .25rem; }
  .st-avail { font-size: .82rem; font-weight: 600; color: var(--navy); margin-top: .25rem; }
  .st-err td { background: #fef2f2; }
  .st-links a { margin-right: 1rem; }
  .st-dl { display: grid; grid-template-columns: 180px 1fr; gap: .45rem 1rem; font-size: .9rem; }
  .st-dl dt { color: var(--muted); }
</style>
"""

# The available-balance hint on the movement forms. A plain string, not an
# f-string, so its braces stay single.
AVAIL_SCRIPT = """
<script>
(function () {
  var data = JSON.parse(document.getElementById('st-bal').textContent);
  var item = document.querySelector('[name=item_id]');
  var proj = document.querySelector('[name=project_id]');
  var out = document.getElementById('st-avail');
  var from = out ? out.getAttribute('data-from') : '';
  function show() {
    if (!out || !item) return;
    var it = data.items[item.value];
    if (!it) { out.textContent = ''; return; }
    var loc = from === 'store' ? 'store' : (proj && proj.value ? 'project:' + proj.value : '');
    var q = loc ? (data.bal[item.value + '|' + loc] || 0) : null;
    var where = from === 'store' ? 'in the main store' : 'at this project';
    out.textContent = 'Unit: ' + it.unit + (q === null ? '' : '. Available ' + where + ': ' + q + ' ' + it.unit);
  }
  if (item) item.addEventListener('change', show);
  if (proj) proj.addEventListener('change', show);
  show();
})();
</script>
"""


def _shell(title: str, body: str) -> str:
    return f'''<!DOCTYPE html><html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1.0"/>
  <title>{B.page_title(title)}</title>{B.HEAD_ICON}
  {BASE_STYLES}{QUOTATION_STYLES}{REGISTER_STYLES}{STOCK_STYLES}{V.VIZ_STYLES}
</head>
<body>
{_nav()}
<main>
{body}
</main>
</body></html>'''


def _xlsx(filename: str, sheets) -> Response:
    return Response(xlsxwrite.workbook(sheets), mimetype=xlsxwrite.MIME,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# =============================================================================
# THE ARITHMETIC, READ THROUGH stockcalc
# =============================================================================
def replay(item_id: str = None) -> SC.Replay:
    ms = moves()
    if item_id:
        ms = [m for m in ms if m.get("item_id") == item_id]
    return SC.Replay(ms)


def store_qty(bals: dict, item_id: str) -> float:
    return (bals.get((item_id, SC.STORE_LOC)) or {}).get("qty", 0.0)


def reversed_ids() -> dict:
    """{original move id: its reversal}."""
    return {m.get("reverses"): m for m in moves() if m.get("kind") == "reversal"}


def low_stock(bals: dict = None) -> list:
    """Active items at or below their reorder level on store stock, lowest cover first."""
    bals = bals if bals is not None else replay().balances
    out = []
    for it in _sorted_items():
        q = store_qty(bals, it["id"])
        if SC.is_low(q, it.get("reorder_level")):
            out.append((it, q))
    return sorted(out, key=lambda t: (t[1] / float(t[0].get("reorder_level") or 1), t[0]["code"]))


def issue_rate(item_id: str, today: str = None) -> float:
    """Average quantity issued per day from the store over COVER_WINDOW_DAYS (net of returns)."""
    today = today or _today()
    start = (datetime.date.fromisoformat(today)
             - datetime.timedelta(days=COVER_WINDOW_DAYS - 1)).isoformat()
    n = SC.net_by_kind(moves(), item_id=item_id, date_from=start, date_to=today)
    return max(0.0, n["issue"] - n["return"]) / COVER_WINDOW_DAYS


def days_cover(qty: float, rate: float):
    return None if rate <= 0 else qty / rate


def consumed_on(day: str) -> list:
    """Consumption entries on one date that have not been reversed."""
    rev = reversed_ids()
    return [m for m in moves() if m.get("kind") == "consume" and m.get("date") == day
            and m.get("id") not in rev]


# =============================================================================
# CHART DATA — read by the stockviz charts on the Stores pages (7 Dec 2026)
# =============================================================================
CHART_DAYS = 30


def day_list(end: str, n: int) -> list:
    """The n dates ending on `end`, oldest first."""
    e = datetime.date.fromisoformat(end)
    return [(e - datetime.timedelta(days=n - 1 - i)).isoformat() for i in range(n)]


def days_between(d1: str, d2: str, cap: int = 180) -> list:
    """Every date from d1 to d2 inclusive, keeping the last `cap` of them."""
    a, b = datetime.date.fromisoformat(d1), datetime.date.fromisoformat(d2)
    if b < a:
        return []
    n = (b - a).days + 1
    return day_list(d2, min(n, cap))


def daily_net(kind: str, days: list, rp: SC.Replay = None, project_id: str = "",
              item_id: str = "") -> tuple:
    """({day: value at cost}, {day: quantity}) for one movement kind over `days`,
    net of reversals: a reversal takes its original's kind back out on its own date."""
    rp = rp or replay()
    by_id = {m["id"]: m for m in moves()}
    want = set(days)
    val, qty = {d: 0.0 for d in days}, {d: 0.0 for d in days}
    for m in moves():
        base, sign = m, 1
        if m.get("kind") == "reversal":
            base, sign = by_id.get(m.get("reverses")) or {}, -1
        if base.get("kind") != kind or m.get("date") not in want:
            continue
        if project_id and (base.get("project_id") or "") != project_id:
            continue
        if item_id and m.get("item_id") != item_id:
            continue
        val[m["date"]] += sign * rp.values.get(m["id"], 0.0)
        qty[m["date"]] += sign * float(m.get("qty") or 0)
    return val, qty


def _flow_chart(days: list, rp: SC.Replay, project_id: str = "", kinds=("inward", "issue", "consume")) -> str:
    series = []
    for k in kinds:
        val, _q2 = daily_net(k, days, rp, project_id=project_id)
        series.append((KIND_LABEL[k], V.KIND_COLOUR[k], [val[d] for d in days]))
    return V.bars_by_day(days, series, tip_fmt=_money,
                         empty_msg="No material moved in the last %d days." % len(days))


def _cover_chart(bals: dict, today: str) -> str:
    rows = []
    for it in _sorted_items():
        q = (bals.get((it["id"], SC.STORE_LOC)) or {}).get("qty", 0.0)
        cover = days_cover(q, issue_rate(it["id"], today))
        if cover is None:
            continue
        shown = min(cover, 45.0)
        rows.append({"label": it["name"], "value": shown, "colour": V.cover_colour(cover),
                     "text": ("45+ days" if cover > 45 else f"{cover:.0f} day{'' if round(cover) == 1 else 's'}"),
                     "tip": f"{it['name']}: {_q(q)} {it['unit']} in store, about {cover:.0f} days at the current issue rate",
                     "href": url_for("stock.ledger_report", item=it["id"], loc=SC.STORE_LOC)})
    rows.sort(key=lambda r: r["value"])
    return V.hbars(rows[:10], max_value=45, marker=(7, "1 week"),
                   empty_msg="Nothing has been issued in the last 30 days, so there is no rate to measure cover by.")


def _value_split(bals: dict) -> str:
    store_v = sum(b["value"] for (iid, loc), b in bals.items() if loc == SC.STORE_LOC)
    by_site = {}
    for (iid, loc), b in bals.items():
        if loc != SC.STORE_LOC and b["value"] > SC.EPS:
            by_site[loc] = by_site.get(loc, 0.0) + b["value"]
    sites = sorted(by_site.items(), key=lambda kv: -kv[1])
    palette = ["#2563eb", "#0891b2", "#7c3aed", "#db2777"]
    parts = [("Main store", "#1f3b63", store_v)]
    for i, (loc, v) in enumerate(sites[:4]):
        parts.append((_loc_label(loc), palette[i], v))
    rest = sum(v for _l, v in sites[4:])
    if rest > SC.EPS:
        parts.append(("Other sites", "#94a3b8", rest))
    total = sum(v for _l, _c, v in parts)
    return V.donut(parts, V.compact_inr(total), "total stock value")


def _top_used_chart(days: list, project_id: str = "") -> str:
    agg = {}
    for pid, it, q, v, n in consumption_rows(project_id, days[0], days[-1]):
        a = agg.setdefault(it.get("id") or it.get("code"), [it, 0.0, 0.0])
        a[1] += q
        a[2] += v
    rows = [{"label": it["name"], "value": v, "colour": V.KIND_COLOUR["consume"],
             "text": V.compact_inr(v), "tip": f"{it['name']}: {_q(q)} {it['unit']} used, {_money(v)} at cost"}
            for it, q, v in sorted(agg.values(), key=lambda a: -a[2])[:8] if v > SC.EPS]
    return V.hbars(rows, empty_msg="Nothing consumed in this period.")


# =============================================================================
# POSTING A MOVEMENT — the one write path every form and the seed go through
# =============================================================================
def _next_seq() -> int:
    return max([int(m.get("seq") or 0) for m in moves()] + [0]) + 1


def post_move(rec: dict) -> tuple:
    """
    Validate stock availability over the whole history and append. Returns
    (move, error). The caller has already checked the fields.
    """
    u = _user()
    seq = _next_seq()
    it = items().get(rec["item_id"]) or {}
    move = {
        "id": str(uuid.uuid4()), "seq": seq, "no": f"MV-{seq:05d}",
        "kind": rec["kind"], "date": rec["date"], "item_id": rec["item_id"],
        "item_code": it.get("code", ""), "item_name": it.get("name", ""),
        "unit": it.get("unit", ""), "qty": round(float(rec["qty"]), 3),
        "rate": round(float(rec.get("rate") or 0), 2) if rec["kind"] == "inward" else None,
        "project_id": rec.get("project_id", ""),
        "project_name": _project_name(rec["project_id"]) if rec.get("project_id") else "",
        "supplier": rec.get("supplier", ""), "ref_doc": rec.get("ref_doc", ""),
        "remarks": rec.get("remarks", ""), "reverses": rec.get("reverses", ""),
        "reason": rec.get("reason", ""),
        "source": rec.get("source", "form"),
        "created_by": u.get("id", ""), "created_by_name": u.get("display_name") or u.get("username") or "",
        "created_at": _now(),
    }
    short = SC.check(moves(), move)
    if short:
        where = _loc_label(short["loc"])
        return None, (f"Not enough stock: this would leave {where} short by "
                      f"{_esc(_q(short['short']))} {_esc(move['unit'])} on {_esc(short['date'])}.")
    STORE.setdefault(MOVES, {})[move["id"]] = move
    return move, ""


def clean_move(kind: str, form) -> tuple:
    """The posted fields of one movement, checked. Returns (data, error)."""
    g = lambda k: str(form.get(k) or "").strip()
    data = {"kind": kind, "date": g("date"), "item_id": g("item_id"), "qty_raw": g("qty"),
            "rate_raw": g("rate"), "project_id": g("project_id"), "supplier": g("supplier"),
            "ref_doc": g("ref_doc"), "remarks": g("remarks")}
    it = items().get(data["item_id"])
    if not _valid_date(data["date"]):
        return data, "Enter a valid date."
    if data["date"] > _today():
        return data, "The date cannot be in the future."
    if not it or not it.get("active", True):
        return data, "Choose a material."
    qty = _num(data["qty_raw"])
    if qty is None or qty <= 0:
        return data, "Quantity must be a number greater than zero."
    data["qty"] = round(qty, 3)
    if kind == "inward":
        rate = _num(data["rate_raw"])
        if rate is None or rate < 0:
            return data, "Rate must be a number, zero or more."
        data["rate"] = rate
        if not data["supplier"]:
            return data, "Enter the supplier."
    else:
        if data["project_id"] not in projects():
            return data, "Choose a project."
    if kind == "consume" and len(data["remarks"]) > 300:
        return data, "Remarks are limited to 300 characters."
    return data, ""


# =============================================================================
# THE DASHBOARD PANEL AND THE REGISTER CAPTION (read by dashboard.py)
# =============================================================================
def card_caption() -> str:
    if not items():
        return "material received, issued, used and left"
    n = len(low_stock())
    return f"{n} item{'' if n == 1 else 's'} at or below reorder level"


def dashboard_panel() -> str:
    """The Stores panel on the dashboard, or "" for a user who cannot open Stores
    or before any material exists."""
    if not items() or not _can("stock.overview"):
        return ""
    today = _today()
    rp = replay()
    low = low_stock(rp.balances)
    used = consumed_on(today)
    used_value = sum(rp.values.get(m["id"], 0.0) for m in used)
    # Rows in the dashboard's own pattern (`rq-row`, as "Recent quotations"
    # draws them), so the panel needs no style of its own on that page.
    ledger = url_for("stock.ledger_report")
    low_rows = "".join(f"""
          <a class="rq-row" href="{ledger}?item={_esc(it['id'])}&amp;loc={SC.STORE_LOC}">
            <div>
              <div class="rq-ref">{_esc(it['name'])}</div>
              <div class="rq-meta"><span class="rq-acct">{_esc(it['code'])}, reorder at {_esc(_q(it.get('reorder_level')))} {_esc(it['unit'])}</span></div>
            </div>
            <div class="rq-right">
              <div class="rq-val">{_esc(_q(q))} {_esc(it['unit'])}</div>
              <div class="rq-date">in store</div>
            </div>
          </a>""" for it, q in low[:6]) or '<div class="none">Every item is above its reorder level.</div>'
    by_proj = {}
    for m in used:
        by_proj.setdefault(m.get("project_id"), []).append(m)
    proj_url = lambda pid: url_for("stock.project_view", pid=pid)   # noqa: E731
    used_rows = "".join(f"""
          <a class="rq-row" href="{proj_url(pid)}">
            <div>
              <div class="rq-ref">{_esc(_project_name(pid))}</div>
              <div class="rq-meta"><span class="rq-acct">{len(ms)} entr{'y' if len(ms) == 1 else 'ies'} logged today</span></div>
            </div>
            <div class="rq-right">
              <div class="rq-val">{_money(sum(rp.values.get(m['id'], 0.0) for m in ms))}</div>
              <div class="rq-date">at cost</div>
            </div>
          </a>""" for pid, ms in sorted(by_proj.items(), key=lambda kv: _project_name(kv[0]))
    ) or '<div class="none">Nothing logged yet today.</div>'
    return f"""
        <div class="zone">
          <div class="zone-hd">
            <h2>Stores</h2>
            <span class="zn-sub">what is left and what was used today</span>
          </div>
        <section class="cols-eq">
          <div class="panel">
            <div class="panel-hd">
              <h2>At or below reorder level: {len(low)}</h2>
              <a href="{url_for('stock.low_report')}">Low-stock report</a>
            </div>
            <div class="panel-bd">{low_rows}</div>
          </div>
          <div class="panel">
            <div class="panel-hd">
              <h2>Consumed today: {_money(used_value)}</h2>
              <a href="{url_for('stock.consumption_report', date_from=today, date_to=today)}">Consumption report</a>
            </div>
            <div class="panel-bd">{used_rows}</div>
          </div>
        </section>
        </div>"""


# =============================================================================
# OVERVIEW — what is left, and what to restock
# =============================================================================
def _status_chip(it, q) -> str:
    if not float(it.get("reorder_level") or 0):
        return '<span class="st-chip st-none">No reorder level</span>'
    if SC.is_low(q, it.get("reorder_level")):
        return '<span class="st-chip st-low">Restock</span>'
    return '<span class="st-chip st-ok">OK</span>'


def form_urls(**kw) -> dict:
    """The four movement forms, by kind. Literal endpoints, so the app's
    link-graph tests can follow every one of them."""
    return {"inward": url_for("stock.receive_material", **kw),
            "issue": url_for("stock.issue_material", **kw),
            "return": url_for("stock.return_to_store", **kw),
            "consume": url_for("stock.log_consumption", **kw)}


def _action_buttons() -> str:
    urls = form_urls()
    acts = [("inward", "Receive material"), ("issue", "Issue to project"),
            ("consume", "Log consumption"), ("return", "Return to store")]
    out = [f'<a class="btn{"" if i == 0 else " btn-ghost"}" href="{urls[k]}">{label}</a>'
           for i, (k, label) in enumerate(acts) if _can(FORM_ENDPOINT[k])]
    return f'<div class="st-acts">{"".join(out)}</div>' if out else ""


@stock_bp.route("/")
def overview():
    # The "Any project" picker below submits here.
    if request.args.get("pid") in projects():
        return redirect(url_for("stock.project_view", pid=request.args["pid"]))
    rp = replay()
    bals = rp.balances
    today = _today()
    store_value = sum(b["value"] for (iid, loc), b in bals.items() if loc == SC.STORE_LOC)
    site_value = sum(b["value"] for (iid, loc), b in bals.items() if loc != SC.STORE_LOC)
    low = low_stock(bals)
    used = consumed_on(today)
    rows = []
    for it in _sorted_items():
        b = bals.get((it["id"], SC.STORE_LOC)) or {"qty": 0.0, "value": 0.0}
        cover = days_cover(b["qty"], issue_rate(it["id"], today))
        rows.append(
            f'<tr><td class="reg-ref">{_esc(it["code"])}</td>'
            f'<td class="st-name"><a href="{url_for("stock.ledger_report", item=it["id"])}">{_esc(it["name"])}</a>'
            f'<span class="reg-sub-line">{_esc(it.get("category"))}</span></td>'
            f'<td>{_esc(it["unit"])}</td><td class="num">{_esc(_q(b["qty"]))}</td>'
            f'<td class="num">{_money(SC.avg_cost(b))}</td><td class="num">{_money(b["value"])}</td>'
            f'<td class="num">{_esc(_q(it.get("reorder_level") or 0))}</td>'
            f'<td class="num">{"-" if cover is None else _esc(f"{cover:.0f}")}</td>'
            f'<td>{_status_chip(it, b["qty"])}</td></tr>')
    empty = ('<tr><td colspan="9">No materials yet. '
             + (f'<a href="{url_for("stock.new_item")}">Add the first material</a>.'
                if _can("stock.new_item") else "") + '</td></tr>')
    site_rows = []
    for pid, p in _sorted_projects():
        pv = sum(b["value"] for (iid, loc), b in bals.items() if loc == SC.proj_loc(pid))
        n = sum(1 for (iid, loc), b in bals.items() if loc == SC.proj_loc(pid) and b["qty"] > 0)
        used_p = SC.net_by_kind(moves(), project_id=pid)
        if not (pv or n or used_p["issue"]):
            continue
        site_rows.append(
            f'<tr><td>{_esc(p.get("name"))}</td><td class="num">{n}</td>'
            f'<td class="num">{_money(pv)}</td>'
            f'<td class="reg-acts"><a class="reg-open" href="{url_for("stock.project_view", pid=pid)}">'
            f'Open</a></td></tr>')
    all_projects = "".join(
        f'<option value="{_esc(pid)}">{_esc(p.get("name"))}</option>' for pid, p in _sorted_projects())
    window = day_list(today, CHART_DAYS)
    charts = ""
    if items():
        charts = ('<div class="viz-grid">'
                  + V.card(f"Material flow, last {CHART_DAYS} days", _flow_chart(window, rp),
                           note="value at cost per day; hover a bar for the figure", wide=True)
                  + V.card("Days of cover left", _cover_chart(bals, today),
                           note="lowest first; red is under a week")
                  + V.card("Where the stock value sits", _value_split(bals))
                  + V.card(f"Most used, last {CHART_DAYS} days", _top_used_chart(window),
                           note="consumption at cost")
                  + '</div>')
    return _shell("Stores", f"""
  <div class="page-top"><h1>Stores <span>Overview</span></h1></div>
  {_flash()}
  {_action_buttons()}
  <div class="st-tiles">
    <div class="st-tile"><div class="lbl">Main store value</div><div class="val">{_money(store_value)}</div>
      <div class="sub">at weighted-average cost</div></div>
    <div class="st-tile"><div class="lbl">At project sites</div><div class="val">{_money(site_value)}</div>
      <div class="sub">issued and not yet used</div></div>
    <div class="st-tile{' warn' if low else ''}"><div class="lbl">Restock now</div>
      <div class="val">{len(low)}</div><div class="sub">items at or below reorder level</div></div>
    <div class="st-tile"><div class="lbl">Consumed today</div><div class="val">{len(used)}</div>
      <div class="sub">{_money(sum(rp.values.get(m["id"], 0.0) for m in used))} at cost</div></div>
  </div>
  {charts}
  <div class="reg-card">
    <div class="reg-head"><span class="reg-title">Main store</span>
      <span class="reg-note">Days of cover = stock in store divided by the average daily issue
        over the last {COVER_WINDOW_DAYS} days.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr>
      <th>Code</th><th>Item</th><th>Unit</th><th class="num">In store</th>
      <th class="num">Average cost</th><th class="num">Value</th><th class="num">Reorder level</th>
      <th class="num">Days of cover</th><th>Status</th></tr></thead>
      <tbody>{"".join(rows) or empty}</tbody></table></div>
  </div>
  <div class="reg-card">
    <div class="reg-head"><span class="reg-title">Project sites</span>
      <span class="reg-note">material issued, used and left at each project, against its BOQ</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr>
      <th>Project</th><th class="num">Items at site</th><th class="num">Value at site</th>
      <th class="reg-acts">Action</th></tr></thead>
      <tbody>{"".join(site_rows) or '<tr><td colspan="4">No material has been issued to a project yet.</td></tr>'}</tbody>
    </table></div>
    <div style="padding:.8rem 1.1rem;"><form method="GET" action="{url_for('stock.overview')}" class="st-filter">
      <div class="form-group"><label>Any project</label><select name="pid">{all_projects}</select></div>
      <button class="btn btn-ghost" type="submit">Open project materials</button></form></div>
  </div>
  <div class="reg-card"><div class="reg-head"><span class="reg-title">Reports</span></div>
    <div style="padding:.9rem 1.1rem;" class="st-links">
      <a href="{url_for('stock.list_moves')}">All movements</a>
      <a href="{url_for('stock.ledger_report')}">Item stock ledger</a>
      <a href="{url_for('stock.consumption_report')}">Consumption by project</a>
      <a href="{url_for('stock.low_report')}">Low-stock report</a>
      <a href="{url_for('stock.list_items')}">Material master</a>
    </div></div>
""")


# =============================================================================
# THE MATERIAL MASTER
# =============================================================================
@stock_bp.route("/items")
def list_items():
    bals = replay().balances
    specs = STORE.get("specs") or {}
    rows = "".join(
        f'<tr><td class="reg-ref">{_esc(it["code"])}</td><td>{_esc(it["name"])}'
        + (f'<span class="reg-sub-line">From spec {_esc((specs.get(it.get("spec_id")) or {}).get("code") or it.get("spec_code"))}'
           f'{" / " + _esc(it.get("spec_variant")) if it.get("spec_variant") else ""}</span>'
           if it.get("spec_id") else "")
        + f'</td><td>{_esc(it.get("category"))}</td><td>{_esc(it["unit"])}</td>'
        f'<td>{_esc(it.get("hsn"))}</td>'
        f'<td class="num">{_esc(_q(it.get("reorder_level") or 0))}</td>'
        f'<td class="num">{_esc(_q(store_qty(bals, it["id"])))}</td>'
        f'<td>{"Active" if it.get("active", True) else "Inactive"}</td>'
        f'<td class="reg-acts">'
        + (f'<a class="reg-open" href="{url_for("stock.edit_item", id=it["id"])}">Edit</a>'
           if _can("stock.edit_item") else "")
        + '</td></tr>'
        for it in _sorted_items(active_only=False))
    new_btn = (f'<a href="{url_for("stock.new_item")}" class="btn">&#43; New material</a>'
               if _can("stock.new_item") else "")
    return _shell("Material master", f"""
  <div class="page-top"><h1>Material <span>Master</span></h1>{new_btn}</div>
  {_flash()}
  <div class="reg-card"><div class="reg-scroll"><table class="reg-table"><thead><tr>
    <th>Code</th><th>Item</th><th>Category</th><th>Unit</th><th>HSN</th>
    <th class="num">Reorder level</th><th class="num">In store</th><th>Status</th>
    <th class="reg-acts">Action</th></tr></thead>
    <tbody>{rows or '<tr><td colspan="9">No materials yet.</td></tr>'}</tbody></table></div></div>
""")


def _spec_options(selected: str) -> str:
    out = ['<option value="">Do not copy from the spec library</option>']
    for sid, s in sorted((STORE.get("specs") or {}).items(), key=lambda kv: kv[1].get("code") or ""):
        for i, v in enumerate(s.get("variants") or []):
            key = f"{sid}|{i}"
            label = f'{s.get("code")}: {s.get("title")}' + (f' ({v.get("label")})' if v.get("label") else "")
            out.append(f'<option value="{_esc(key)}"{" selected" if key == selected else ""}>'
                       f'{_esc(label)}</option>')
    return "".join(out)


def _item_form(data: dict, error: str, action: str, title: str, has_moves: bool) -> str:
    cats = "".join(f'<option{" selected" if c == data.get("category") else ""}>{_esc(c)}</option>'
                   for c in CATEGORIES)
    units = "".join(f'<option value="{_esc(u)}"></option>' for u in UNITS)
    unit_attr = ' readonly' if has_moves else ""
    unit_note = ('<div class="st-hint">The unit cannot change once movements exist: '
                 'every quantity already recorded is in this unit.</div>' if has_moves else "")
    copy_block = "" if data.get("id") else f"""
      <form method="GET" action="{url_for('stock.new_item')}" class="st-filter" style="margin-bottom:1rem;">
        <div class="form-group" style="flex:1;"><label>Start from a spec library item (copies name, unit and HSN)</label>
          <select name="spec">{_spec_options(data.get('spec_key', ''))}</select></div>
        <button class="btn btn-ghost" type="submit">Copy</button></form>"""
    return _shell(title, f"""
  <div class="page-top"><h1>{_esc(title)}</h1>
    <a href="{url_for('stock.list_items')}" class="btn btn-ghost">&#8592; Back</a></div>
  {_alert(error)}
  <div class="form-section">{copy_block}
  <form method="POST" action="{action}">
    <input type="hidden" name="spec_key" value="{_esc(data.get('spec_key', ''))}"/>
    <div class="fg2">
      <div class="form-group"><label>Item code</label>
        <input type="text" name="code" maxlength="30" value="{_esc(data.get('code'))}"/></div>
      <div class="form-group"><label>Category</label><select name="category">{cats}</select></div>
    </div>
    <div class="form-group"><label>Item name</label>
      <input type="text" name="name" maxlength="160" value="{_esc(data.get('name'))}"/></div>
    <div class="fg2">
      <div class="form-group"><label>Unit</label>
        <input type="text" name="unit" list="st-units" maxlength="12" value="{_esc(data.get('unit'))}"{unit_attr}/>
        <datalist id="st-units">{units}</datalist>{unit_note}</div>
      <div class="form-group"><label>HSN code</label>
        <input type="text" name="hsn" maxlength="10" value="{_esc(data.get('hsn'))}"/></div>
    </div>
    <div class="fg2">
      <div class="form-group"><label>Reorder level (store stock)</label>
        <input type="text" name="reorder_level" value="{_esc(data.get('reorder_level_raw', data.get('reorder_level', '')))}"/>
        <div class="st-hint">The item shows as "Restock" when store stock is at or below this. Leave 0 to not track.</div></div>
      <div class="form-group"><label>Status</label><select name="active">
        <option value="1"{'' if data.get('active', True) is False else ' selected'}>Active</option>
        <option value="0"{' selected' if data.get('active', True) is False else ''}>Inactive (hidden from entry forms)</option>
      </select></div>
    </div>
    <div class="form-group"><label>Notes</label>
      <input type="text" name="notes" maxlength="300" value="{_esc(data.get('notes'))}"/></div>
    <div style="display:flex;gap:.7rem;"><button type="submit" class="btn">Save material</button>
      <a href="{url_for('stock.list_items')}" class="btn btn-ghost">Cancel</a></div>
  </form></div>
""")


def _clean_item(form, item_id: str = "") -> tuple:
    g = lambda k: str(form.get(k) or "").strip()
    data = {"code": g("code").upper(), "name": " ".join(g("name").split()), "category": g("category"),
            "unit": g("unit"), "hsn": g("hsn"), "reorder_level_raw": g("reorder_level"),
            "notes": g("notes"), "active": g("active") != "0", "spec_key": g("spec_key")}
    if item_id:
        data["id"] = item_id
    if not data["code"] or not all(ch.isalnum() or ch in "-_/." for ch in data["code"]):
        return data, "Item code is required: letters, digits and - _ / . only."
    if any(i.get("code") == data["code"] and i["id"] != item_id for i in items().values()):
        return data, f"Item code {_esc(data['code'])} is already used."
    if not data["name"]:
        return data, "Item name is required."
    if data["category"] not in CATEGORIES:
        return data, "Choose a category."
    if not data["unit"]:
        return data, "Unit is required."
    lvl = _num(data["reorder_level_raw"] or "0")
    if lvl is None or lvl < 0:
        return data, "Reorder level must be a number, zero or more."
    data["reorder_level"] = round(lvl, 3)
    return data, ""


def _spec_prefill(key: str) -> dict:
    sid, _, idx = str(key or "").partition("|")
    s = (STORE.get("specs") or {}).get(sid)
    try:
        v = (s or {}).get("variants", [])[int(idx)]
    except (ValueError, IndexError, TypeError):
        return {}
    name = s.get("title", "") + (f", {v.get('label')}" if v.get("label") else "")
    return {"name": name, "unit": v.get("unit", ""), "hsn": s.get("supply_hsn", ""),
            "spec_key": key, "code": ""}


@stock_bp.route("/items/new", methods=["GET", "POST"])
def new_item():
    data, error = {"category": CATEGORIES[0], "unit": "Nos", "active": True}, ""
    if request.method == "GET" and request.args.get("spec"):
        data.update(_spec_prefill(request.args.get("spec")))
    if request.method == "POST":
        data, error = _clean_item(request.form)
        if not error:
            iid = str(uuid.uuid4())
            u = _user()
            rec = {k: data[k] for k in ("code", "name", "category", "unit", "hsn",
                                        "reorder_level", "notes", "active")}
            sid, _, idx = data["spec_key"].partition("|")
            spec = (STORE.get("specs") or {}).get(sid)
            if spec:
                try:
                    rec["spec_variant"] = (spec.get("variants") or [])[int(idx)].get("label", "")
                except (ValueError, IndexError):
                    rec["spec_variant"] = ""
                rec["spec_id"], rec["spec_code"] = sid, spec.get("code", "")
            rec.update(id=iid, created_by=u.get("id", ""), created_at=_now(),
                       updated_by=u.get("id", ""), updated_at=_now())
            items()[iid] = rec
            return redirect(url_for("stock.list_items", msg=f"Material {rec['code']} saved.",
                                    type="success"))
    return _item_form(data, error, url_for("stock.new_item"), "New material", False)


@stock_bp.route("/items/edit/<id>", methods=["GET", "POST"])
def edit_item(id: str):
    it = items().get(id)
    if not it:
        return redirect(url_for("stock.list_items", msg="Material not found.", type="error"))
    has_moves = any(m.get("item_id") == id for m in moves())
    data, error = dict(it), ""
    if request.method == "POST":
        data, error = _clean_item(request.form, id)
        if not error and has_moves and data["unit"] != it.get("unit"):
            error = "The unit cannot change once movements exist."
        if not error:
            it.update({k: data[k] for k in ("code", "name", "category", "unit", "hsn",
                                            "reorder_level", "notes", "active")})
            it.update(updated_by=_user().get("id", ""), updated_at=_now())
            return redirect(url_for("stock.list_items", msg=f"Material {it['code']} updated.",
                                    type="success"))
    return _item_form(data, error, url_for("stock.edit_item", id=id), "Edit material", has_moves)


# =============================================================================
# MOVEMENT FORMS — receive, issue, return, consume
# =============================================================================
FORM_COPY = {
    "inward":  ("Receive material", "Material received into the main store from a supplier."),
    "issue":   ("Issue to project", "Material sent from the main store to a project site."),
    "return":  ("Return to store", "Unused material sent back from a project site to the main store."),
    "consume": ("Log consumption", "Material used at a project site today (or on the date given)."),
}
FORM_ENDPOINT = {"inward": "stock.receive_material", "issue": "stock.issue_material",
                 "return": "stock.return_to_store", "consume": "stock.log_consumption"}


def _balances_json() -> str:
    bals = replay().balances
    return P.json_for_script({
        "items": {iid: {"unit": it.get("unit", "")} for iid, it in items().items()},
        "bal": {f"{iid}|{loc}": round(b["qty"], 3) for (iid, loc), b in bals.items()}})


def _suppliers() -> list:
    names = {a.get("company") for a in (STORE.get("addresses") or {}).values()
             if a.get("type") == "vendor" and a.get("company")}
    names |= {m.get("supplier") for m in moves() if m.get("supplier")}
    return sorted(n for n in names if n)


def _move_form(kind: str, data: dict, error: str) -> str:
    title, intro = FORM_COPY[kind]
    item_opts = '<option value="">Choose a material</option>' + "".join(
        f'<option value="{_esc(it["id"])}"{" selected" if it["id"] == data.get("item_id") else ""}>'
        f'{_esc(it["code"])}: {_esc(it["name"])} ({_esc(it["unit"])})</option>' for it in _sorted_items())
    proj_opts = '<option value="">Choose a project</option>' + "".join(
        f'<option value="{_esc(pid)}"{" selected" if pid == data.get("project_id") else ""}>'
        f'{_esc(p.get("name"))}</option>' for pid, p in _sorted_projects())
    project_field = "" if kind == "inward" else f"""
      <div class="form-group"><label>Project</label><select name="project_id">{proj_opts}</select></div>"""
    rate_field = "" if kind != "inward" else f"""
      <div class="form-group"><label>Rate per unit (&#8377;, before GST)</label>
        <input type="text" name="rate" value="{_esc(data.get('rate_raw', ''))}"/></div>"""
    supplier_field = "" if kind != "inward" else f"""
      <div class="form-group"><label>Supplier</label>
        <input type="text" name="supplier" list="st-sup" maxlength="120" value="{_esc(data.get('supplier'))}"/>
        <datalist id="st-sup">{"".join(f'<option value="{_esc(s)}"></option>' for s in _suppliers())}</datalist></div>"""
    ref_label = {"inward": "Reference doc no. (supplier invoice or GRN)",
                 "issue": "Reference doc no. (challan or indent, optional)",
                 "return": "Reference doc no. (optional)", "consume": ""}[kind]
    ref_field = "" if kind == "consume" else f"""
      <div class="form-group"><label>{ref_label}</label>
        <input type="text" name="ref_doc" maxlength="60" value="{_esc(data.get('ref_doc'))}"/></div>"""
    from_loc = "store" if kind == "issue" else ("project" if kind in ("return", "consume") else "")
    who = _user()
    logged_by = (f'<div class="st-hint">Logged by {_esc(who.get("display_name") or who.get("username"))}, '
                 f'with the time of saving.</div>')
    upload = (f'<a class="btn btn-ghost" href="{url_for("stock.inward_upload")}">Upload from Excel</a>'
              if kind == "inward" and _can("stock.inward_upload") else "")
    return _shell(title, f"""
  <div class="page-top"><h1>{_esc(title)}</h1>
    <div style="display:flex;gap:.6rem;">{upload}<a href="{url_for('stock.overview')}" class="btn btn-ghost">&#8592; Stores</a></div></div>
  {_alert(error)}
  <form method="POST" action="{form_urls()[kind]}">
    <div class="form-section">
      <div class="section-title">{_esc(intro)}</div>
      <div class="fg2">
        <div class="form-group"><label>Date</label>
          <input type="date" name="date" max="{_today()}" value="{_esc(data.get('date') or _today())}"/></div>
        {project_field or '<div></div>'}
      </div>
      <div class="form-group"><label>Material</label><select name="item_id">{item_opts}</select>
        <div class="st-avail" id="st-avail" data-from="{from_loc}"></div></div>
      <div class="fg2">
        <div class="form-group"><label>Quantity</label>
          <input type="text" name="qty" value="{_esc(data.get('qty_raw', ''))}"/></div>
        {rate_field or '<div></div>'}
      </div>
      <div class="fg2">{supplier_field}{ref_field}</div>
      <div class="form-group"><label>Remarks</label>
        <input type="text" name="remarks" maxlength="300" value="{_esc(data.get('remarks'))}"/>{logged_by}</div>
    </div>
    <div style="display:flex;gap:.7rem;"><button type="submit" class="btn">Save</button>
      <a href="{url_for('stock.overview')}" class="btn btn-ghost">Cancel</a></div>
  </form>
  <script type="application/json" id="st-bal">{_balances_json()}</script>
  {AVAIL_SCRIPT}
""")


def _movement_route(kind: str):
    data, error = {"date": _today(), "project_id": request.args.get("project", ""),
                   "item_id": request.args.get("item", "")}, ""
    if request.method == "POST":
        data, error = clean_move(kind, request.form)
        if not error:
            move, error = post_move(data)
            if move:
                msg = (f"{move['no']} saved: {KIND_LABEL[kind].lower()}, {_q(move['qty'])} "
                       f"{move['unit']} of {move['item_name']}.")
                return redirect(form_urls(msg=msg, type="success",
                                          project=move.get("project_id", ""))[kind])
    flash = _flash()
    page = _move_form(kind, data, error)
    return page.replace("<form method=\"POST\"", flash + "<form method=\"POST\"", 1) if flash else page


@stock_bp.route("/inward", methods=["GET", "POST"])
def receive_material():
    return _movement_route("inward")


@stock_bp.route("/issue", methods=["GET", "POST"])
def issue_material():
    return _movement_route("issue")


@stock_bp.route("/return", methods=["GET", "POST"])
def return_to_store():
    return _movement_route("return")


@stock_bp.route("/consume", methods=["GET", "POST"])
def log_consumption():
    return _movement_route("consume")


# =============================================================================
# EXCEL UPLOAD FOR INWARD — template, check, confirm
# =============================================================================
@stock_bp.route("/inward/template")
def inward_template():
    rows = [UPLOAD_COLUMNS]
    sample = _sorted_items()[:2]
    for it in sample:
        rows.append([it["code"], 10, 100, "Supplier name", _today(), "INV-001", ""])
    guide = [["Column", "What to enter"],
             ["Item code", "The code from the material master (Stores, Material master)."],
             ["Quantity", "A number greater than zero, in the item's unit."],
             ["Rate", "Rate per unit in rupees, before GST. Zero or more."],
             ["Supplier", "Required."],
             ["Date", "YYYY-MM-DD, or an Excel date. Not in the future."],
             ["Reference doc no", "Supplier invoice or GRN number. Optional."],
             ["Remarks", "Optional."],
             ["", ""], ["Codes in use", ""]] + [[it["code"], f'{it["name"]} ({it["unit"]})']
                                                for it in _sorted_items()]
    return _xlsx("inward-template.xlsx", [("Inward", rows), ("How to fill", guide)])


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def parse_upload_rows(grid_rows: list) -> tuple:
    """
    [[row number, [cell, ...]], ...] -> (rows, problems). Finds the header row
    by its "Item code" cell, maps the columns by their headings, and checks
    every data row the way the manual form does. Nothing is guessed: an unknown
    code, a blank supplier or a bad number is a problem for that row.
    """
    header_at, cols = None, {}
    for idx, (_r, vals) in enumerate(grid_rows):
        names = [_cell_text(v).lower() for v in vals]
        if "item code" in names:
            header_at = idx
            for c, n in enumerate(names):
                for want in UPLOAD_COLUMNS:
                    if n == want.lower():
                        cols[want] = c
            break
    if header_at is None:
        return [], ["No header row found. Use the template: the first row must start with "
                    "\"Item code\"."]
    missing = [c for c in UPLOAD_COLUMNS[:5] if c not in cols]
    if missing:
        return [], [f"Missing column{'s' if len(missing) > 1 else ''}: {', '.join(missing)}."]
    by_code = {it["code"]: it for it in items().values() if it.get("active", True)}
    out, problems = [], []
    for r, vals in grid_rows[header_at + 1:]:
        cell = lambda name: (vals[cols[name]] if name in cols and cols[name] < len(vals) else None)
        if all(_cell_text(v) == "" for v in vals):
            continue
        code = _cell_text(cell("Item code")).upper()
        date = _cell_text(cell("Date"))[:10]
        row = {"row": r, "item_code": code, "qty_raw": _cell_text(cell("Quantity")),
               "rate_raw": _cell_text(cell("Rate")), "supplier": _cell_text(cell("Supplier")),
               "date": date, "ref_doc": _cell_text(cell("Reference doc no"))[:60],
               "remarks": _cell_text(cell("Remarks"))[:300]}
        it = by_code.get(code)
        row["item_id"] = it["id"] if it else ""
        form = dict(row, qty=row["qty_raw"], rate=row["rate_raw"])
        _data, err = clean_move("inward", form)
        if not it:
            err = f"Unknown item code \"{_esc(code)}\"." if code else "Item code is blank."
        if err:
            problems.append(f"Row {r}: {err}")
        out.append(row)
    if not out and not problems:
        problems.append("The sheet has a header row and no data rows.")
    if len(out) > MAX_UPLOAD_ROWS:
        problems.append(f"At most {MAX_UPLOAD_ROWS} rows per upload.")
    return out, problems


def _upload_page(error: str = "", rows=None, problems=None) -> str:
    preview = ""
    if rows and not problems:
        by_id = items()
        body = "".join(
            f'<tr><td>{r["row"]}</td><td class="reg-ref">{_esc(r["item_code"])}</td>'
            f'<td>{_esc(by_id[r["item_id"]]["name"])}</td><td class="num">{_esc(r["qty_raw"])} '
            f'{_esc(by_id[r["item_id"]]["unit"])}</td><td class="num">{_esc(r["rate_raw"])}</td>'
            f'<td>{_esc(r["supplier"])}</td><td>{_esc(r["date"])}</td><td>{_esc(r["ref_doc"])}</td></tr>'
            for r in rows)
        preview = f"""
  <div class="reg-card"><div class="reg-head"><span class="reg-title">Check before saving</span>
    <span class="reg-note">{len(rows)} row{'' if len(rows) == 1 else 's'}, all valid. Nothing is saved until you confirm.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr><th>Row</th><th>Code</th><th>Item</th>
      <th class="num">Quantity</th><th class="num">Rate</th><th>Supplier</th><th>Date</th><th>Reference</th></tr></thead>
      <tbody>{body}</tbody></table></div>
    <form method="POST" action="{url_for('stock.inward_upload')}" style="padding:.9rem 1.1rem;display:flex;gap:.7rem;">
      <input type="hidden" name="confirm_rows" value="{_esc(json.dumps(rows))}"/>
      <button class="btn" type="submit">Confirm and save {len(rows)} receipt{'' if len(rows) == 1 else 's'}</button>
      <a class="btn btn-ghost" href="{url_for('stock.inward_upload')}">Start again</a></form></div>"""
    prob = ""
    if problems:
        prob = ('<div class="alert alert-error"><b>Nothing was saved. Fix these rows and upload again:</b><br/>'
                + "<br/>".join(problems[:50])
                + (f"<br/>and {len(problems) - 50} more." if len(problems) > 50 else "") + "</div>")
    return _shell("Upload inward from Excel", f"""
  <div class="page-top"><h1>Upload <span>Inward</span></h1>
    <a href="{url_for('stock.receive_material')}" class="btn btn-ghost">&#8592; Manual entry</a></div>
  {_alert(error)}{prob}
  <div class="form-section">
    <div class="section-title">Receive many lines at once</div>
    <p class="st-hint">Download the template, fill one row per receipt, and upload it. Every row is
      checked first; if any row has a problem, nothing is saved.</p>
    <p><a class="btn btn-ghost" href="{url_for('stock.inward_template')}">Download template (.xlsx)</a></p>
    <form method="POST" action="{url_for('stock.inward_upload')}" enctype="multipart/form-data"
          class="st-filter">
      <div class="form-group"><label>Excel file (.xlsx or .xls)</label>
        <input type="file" name="file" accept=".xlsx,.xls"/></div>
      <button class="btn" type="submit">Check file</button>
    </form>
  </div>{preview}
""")


@stock_bp.route("/inward/upload", methods=["GET", "POST"])
def inward_upload():
    if request.method == "GET":
        return _upload_page()
    if request.form.get("confirm_rows"):
        try:
            rows = json.loads(request.form["confirm_rows"])
            assert isinstance(rows, list)
        except (ValueError, AssertionError):
            return _upload_page("The confirmation could not be read. Upload the file again.")
        grid = [[r.get("row"), [r.get("item_code"), r.get("qty_raw"), r.get("rate_raw"),
                                r.get("supplier"), r.get("date"), r.get("ref_doc"), r.get("remarks")]]
                for r in rows if isinstance(r, dict)]
        rows, problems = parse_upload_rows([[0, UPLOAD_COLUMNS]] + grid)
        if problems:
            return _upload_page(rows=rows, problems=problems)
        saved = []
        for r in rows:
            data, _err = clean_move("inward", dict(r, qty=r["qty_raw"], rate=r["rate_raw"]))
            data["source"] = "excel"
            move, err = post_move(data)
            if move:
                saved.append(move["no"])
        msg = f"{len(saved)} receipt{'' if len(saved) == 1 else 's'} saved from Excel"
        msg += f" ({saved[0]} to {saved[-1]})." if saved else "."
        return redirect(url_for("stock.list_moves", msg=msg, type="success", kind="inward"))
    f = request.files.get("file")
    if not f or not (f.filename or "").strip():
        return _upload_page("Choose a file to upload.")
    import sheetimport
    try:
        book = sheetimport.read(f.read(), f.filename)
    except sheetimport.Refused as exc:
        return _upload_page(_esc(str(exc)))
    except ImportError:
        return _upload_page("The Excel reader is not installed on this server.")
    grid = next((g for g in book.get("grid") or [] if g), None)
    if not grid:
        return _upload_page("No readable sheet in that file.")
    rows, problems = parse_upload_rows(grid.get("rows") or [])
    return _upload_page(rows=rows, problems=problems)


# =============================================================================
# THE MOVEMENT REGISTER, ONE MOVEMENT, AND REVERSAL
# =============================================================================
def _from_to(m: dict, original: dict = None) -> tuple:
    lg = SC.legs(m, original)
    src = next((loc for loc, s in lg if s < 0), None)
    dst = next((loc for loc, s in lg if s > 0), None)
    frm = _loc_label(src) if src else (m.get("supplier") or "Supplier")
    to = _loc_label(dst) if dst else "Used at site"
    if m.get("kind") == "reversal" and original and original.get("kind") == "inward":
        to = original.get("supplier") or "Supplier"
    return frm, to


def _filter_moves(args) -> list:
    kind, item, pid = args.get("kind", ""), args.get("item", ""), args.get("project", "")
    d1, d2 = args.get("date_from", ""), args.get("date_to", "")
    by_id = {m["id"]: m for m in moves()}
    out = []
    for m in moves():
        base = by_id.get(m.get("reverses"), {}) if m.get("kind") == "reversal" else m
        if kind and m.get("kind") != kind:
            continue
        if item and m.get("item_id") != item:
            continue
        if pid and (base.get("project_id") or "") != pid:
            continue
        if (d1 and m.get("date", "") < d1) or (d2 and m.get("date", "") > d2):
            continue
        out.append(m)
    return sorted(out, key=SC.order_key, reverse=True)


def _filter_form(base: str, args, kinds=True, item=True, project=True, dates=True) -> str:
    """The filter bar. `base` is the page's own URL (a literal url_for at the caller)."""
    parts = []
    if kinds:
        parts.append('<div class="form-group"><label>Type</label><select name="kind"><option value="">All types</option>'
                     + "".join(f'<option value="{k}"{" selected" if args.get("kind") == k else ""}>{v}</option>'
                               for k, v in KIND_LABEL.items()) + '</select></div>')
    if item:
        parts.append('<div class="form-group"><label>Material</label><select name="item"><option value="">All materials</option>'
                     + "".join(f'<option value="{_esc(it["id"])}"{" selected" if args.get("item") == it["id"] else ""}>'
                               f'{_esc(it["code"])}: {_esc(it["name"])}</option>'
                               for it in _sorted_items(active_only=False)) + '</select></div>')
    if project:
        parts.append('<div class="form-group"><label>Project</label><select name="project"><option value="">All projects</option>'
                     + "".join(f'<option value="{_esc(pid)}"{" selected" if args.get("project") == pid else ""}>'
                               f'{_esc(p.get("name"))}</option>' for pid, p in _sorted_projects())
                     + '</select></div>')
    if dates:
        parts.append(f'<div class="form-group"><label>From</label><input type="date" name="date_from" '
                     f'value="{_esc(args.get("date_from"))}"/></div>'
                     f'<div class="form-group"><label>To</label><input type="date" name="date_to" '
                     f'value="{_esc(args.get("date_to"))}"/></div>')
    keep = {k: v for k, v in args.items() if k in ("kind", "item", "project", "date_from", "date_to") and v}
    from urllib.parse import urlencode
    export = base + "?" + urlencode(dict(keep, export="xlsx"))
    return f"""
  <div class="form-section" style="padding:1rem;margin-bottom:1rem;">
    <form method="GET" action="{base}" class="st-filter">{"".join(parts)}
      <button type="submit" class="btn btn-ghost">Filter</button>
      <a href="{base}" class="btn btn-ghost">Clear</a>
      <a href="{export}" class="btn btn-ghost">Export to Excel</a></form></div>"""


def _moves_viz(rows: list, rp: SC.Replay, rev: dict) -> str:
    """Per-type tiles and the daily activity chart over the filtered movements."""
    if not rows:
        return ""
    order = ["inward", "issue", "return", "consume", "reversal"]
    count = {k: 0 for k in order}
    value = {k: 0.0 for k in order}
    for m in rows:
        k = m.get("kind")
        if k not in count:
            continue
        count[k] += 1
        if m["id"] not in rev and k != "reversal":
            value[k] += rp.values.get(m["id"], 0.0)
    tiles = "".join(
        f'<div class="viz-kind" style="border-left-color:{V.KIND_COLOUR[k]}">'
        f'<div class="lbl">{_esc(KIND_LABEL.get(k, k))}</div><div class="val">{count[k]}</div>'
        f'<div class="sub">{"corrections" if k == "reversal" else _money(value[k]) + " at cost"}</div></div>'
        for k in order if count[k] or k != "reversal")
    last = max(m.get("date", "") for m in rows)
    first = min(m.get("date", "") for m in rows)
    days = days_between(first, last, cap=60)
    per = {k: {d: 0 for d in days} for k in order}
    for m in rows:
        if m.get("kind") in per and m.get("date") in per[m["kind"]]:
            per[m["kind"]][m["date"]] += 1
    series = [(KIND_LABEL.get(k, k), V.KIND_COLOUR[k], [per[k][d] for d in days])
              for k in order if any(per[k].values())]
    note = "entries per day by type" + (" (latest 60 days of the range)" if len(days) == 60 else "")
    chart = V.bars_by_day(days, series, stacked=True, fmt=V.compact_num,
                          tip_fmt=lambda v: f"{v:.0f} entr{'y' if round(v) == 1 else 'ies'}")
    return (f'<div class="viz-kinds">{tiles}</div><div class="viz-grid">'
            + V.card("Daily activity", chart, note=note, wide=True) + '</div>')


@stock_bp.route("/moves")
def list_moves():
    rows = _filter_moves(request.args)
    by_id = {m["id"]: m for m in moves()}
    rev = reversed_ids()
    rp = replay()
    if request.args.get("export") == "xlsx":
        sheet = [["No", "Date", "Type", "Item code", "Item", "Quantity", "Unit", "From", "To",
                  "Rate", "Value at cost", "Supplier", "Reference", "Remarks", "Logged by",
                  "Logged at", "Status"]]
        for m in rows:
            o = by_id.get(m.get("reverses"))
            frm, to = _from_to(m, o)
            status = (f"Reversed by {rev[m['id']]['no']}" if m["id"] in rev
                      else (f"Reversal of {o['no']}" if o else ""))
            sheet.append([m["no"], m["date"], KIND_LABEL.get(m["kind"]), m["item_code"], m["item_name"],
                          m["qty"], m["unit"], frm, to, m.get("rate"), round(rp.values.get(m["id"], 0), 2),
                          m.get("supplier"), m.get("ref_doc"), m.get("remarks") or m.get("reason"),
                          m.get("created_by_name"), m.get("created_at"), status])
        return _xlsx("stock-movements.xlsx", [("Movements", sheet)])
    body = []
    for m in rows[:1000]:
        o = by_id.get(m.get("reverses"))
        frm, to = _from_to(m, o)
        status = ""
        cls = ""
        if m["id"] in rev:
            status = f'<span class="st-chip st-none">Reversed by {_esc(rev[m["id"]]["no"])}</span>'
            cls = ' class="st-rev"'
        elif o:
            status = f'<span class="st-chip st-low">Reversal of {_esc(o["no"])}</span>'
        body.append(
            f'<tr><td class="reg-ref"><a href="{url_for("stock.view_move", id=m["id"])}">{_esc(m["no"])}</a></td>'
            f'<td>{_esc(m["date"])}</td><td>{_esc(KIND_LABEL.get(m["kind"]))}</td>'
            f'<td{cls}>{_esc(m["item_name"])}<span class="reg-sub-line">{_esc(m["item_code"])}</span></td>'
            f'<td class="num">{_esc(_q(m["qty"]))} {_esc(m["unit"])}</td>'
            f'<td>{_esc(frm)}</td><td>{_esc(to)}</td>'
            f'<td class="num">{_money(rp.values.get(m["id"], 0))}</td>'
            f'<td>{_esc(m.get("ref_doc"))}</td>'
            f'<td>{_esc(m.get("created_by_name"))}<span class="reg-sub-line">{_esc(m.get("created_at"))}</span></td>'
            f'<td>{status}</td></tr>')
    viz = _moves_viz(rows, rp, rev)
    more = (f'<div class="reg-note" style="padding:.6rem 1.1rem;">Showing the latest 1,000 of {len(rows)}. '
            f'Narrow the filter or export to Excel for all.</div>' if len(rows) > 1000 else "")
    return _shell("Stock movements", f"""
  <div class="page-top"><h1>Stock <span>Movements</span></h1>
    <a href="{url_for('stock.overview')}" class="btn btn-ghost">&#8592; Stores</a></div>
  {_flash()}{_action_buttons()}
  {_filter_form(url_for('stock.list_moves'), request.args)}
  {viz}
  <div class="reg-card"><div class="reg-head"><span class="reg-title">{len(rows)} movement{'' if len(rows) == 1 else 's'}</span>
    <span class="reg-note">Entries are never edited or deleted. A mistake is corrected by reversing it.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr><th>No</th><th>Date</th><th>Type</th>
      <th>Item</th><th class="num">Quantity</th><th>From</th><th>To</th><th class="num">Value at cost</th>
      <th>Reference</th><th>Logged by</th><th>Status</th></tr></thead>
      <tbody>{"".join(body) or '<tr><td colspan="11">No movements match.</td></tr>'}</tbody></table></div>{more}</div>
""")


@stock_bp.route("/move/<id>")
def view_move(id: str):
    m = (STORE.get(MOVES) or {}).get(id)
    if not m:
        return redirect(url_for("stock.list_moves", msg="Movement not found.", type="error"))
    by_id = {x["id"]: x for x in moves()}
    o = by_id.get(m.get("reverses"))
    rev = reversed_ids().get(id)
    frm, to = _from_to(m, o)
    value = replay(m["item_id"]).values.get(id, 0)
    action = ""
    if rev:
        action = (f'<div class="alert alert-error">This entry was reversed by '
                  f'<a href="{url_for("stock.view_move", id=rev["id"])}">{_esc(rev["no"])}</a> '
                  f'on {_esc(rev["date"])}.</div>')
    elif m["kind"] != "reversal" and _can("stock.reverse_move"):
        action = (f'<a class="btn" href="{url_for("stock.reverse_move", id=id)}">Reverse this entry</a>')
    rows = [("Number", m["no"]), ("Type", KIND_LABEL.get(m["kind"])), ("Date", m["date"]),
            ("Material", f'{m["item_code"]}: {m["item_name"]}'), ("Quantity", f'{_q(m["qty"])} {m["unit"]}'),
            ("From", frm), ("To", to)]
    if m.get("rate") is not None:
        rows.append(("Rate per unit", f'Rs {inr(m["rate"])}' if m["rate"] >= 1 else f'Rs {m["rate"]}'))
    rows += [("Value at cost", f"Rs {inr(value)}"), ("Supplier", m.get("supplier")),
             ("Reference doc no.", m.get("ref_doc")), ("Remarks", m.get("remarks")),
             ("Reason for reversal", m.get("reason")),
             ("Reverses", o["no"] if o else ""), ("Logged by", m.get("created_by_name")),
             ("Logged at", m.get("created_at")),
             ("Entered from", {"excel": "Excel upload", "seed": "Demo data"}.get(m.get("source"), "Form"))]
    dl = "".join(f"<dt>{_esc(k)}</dt><dd>{_esc(v)}</dd>" for k, v in rows if v not in (None, ""))
    return _shell(f"Movement {m['no']}", f"""
  <div class="page-top"><h1>Movement <span>{_esc(m['no'])}</span></h1>
    <a href="{url_for('stock.list_moves')}" class="btn btn-ghost">&#8592; Movements</a></div>
  {_flash()}
  <div class="form-section"><dl class="st-dl">{dl}</dl></div>
  {action}
""")


@stock_bp.route("/reverse/<id>", methods=["GET", "POST"])
def reverse_move(id: str):
    m = (STORE.get(MOVES) or {}).get(id)
    if not m:
        return redirect(url_for("stock.list_moves", msg="Movement not found.", type="error"))
    if m["kind"] == "reversal":
        return redirect(url_for("stock.view_move", id=id, type="error",
                                msg="A reversal cannot itself be reversed. Post a new entry instead."))
    if id in reversed_ids():
        return redirect(url_for("stock.view_move", id=id, type="error",
                                msg="This entry has already been reversed."))
    data, error = {"date": max(_today(), m["date"]), "reason": ""}, ""
    if request.method == "POST":
        data = {"date": str(request.form.get("date") or "").strip(),
                "reason": " ".join(str(request.form.get("reason") or "").split())[:300]}
        if not _valid_date(data["date"]) or data["date"] > _today():
            error = "Enter a valid date that is not in the future."
        elif data["date"] < m["date"]:
            error = f"The reversal cannot be dated before the entry it reverses ({_esc(m['date'])})."
        elif not data["reason"]:
            error = "Give the reason for the reversal."
        if not error:
            move, error = post_move({"kind": "reversal", "date": data["date"], "item_id": m["item_id"],
                                     "qty": m["qty"], "project_id": m.get("project_id", ""),
                                     "reverses": id, "reason": data["reason"], "remarks": "",
                                     "supplier": "", "ref_doc": ""})
            if move:
                return redirect(url_for("stock.view_move", id=move["id"], type="success",
                                        msg=f"{move['no']} saved: {m['no']} is reversed."))
    frm, to = _from_to(m)
    return _shell("Reverse movement", f"""
  <div class="page-top"><h1>Reverse <span>{_esc(m['no'])}</span></h1>
    <a href="{url_for('stock.view_move', id=id)}" class="btn btn-ghost">&#8592; Back</a></div>
  {_alert(error)}
  <div class="form-section">
    <div class="section-title">This posts a new entry that cancels {_esc(m['no'])}</div>
    <p>{_esc(KIND_LABEL.get(m['kind']))} on {_esc(m['date'])}: {_esc(_q(m['qty']))} {_esc(m['unit'])} of
      {_esc(m['item_name'])}, from {_esc(frm)} to {_esc(to)}.</p>
    <p class="st-hint">The original entry stays in the ledger unchanged and is shown as reversed.
      If the quantity was wrong, reverse it and then post the correct entry.</p>
    <form method="POST" action="{url_for('stock.reverse_move', id=id)}">
      <div class="fg2">
        <div class="form-group"><label>Date of reversal</label>
          <input type="date" name="date" min="{_esc(m['date'])}" max="{_today()}" value="{_esc(data['date'])}"/></div>
        <div class="form-group"><label>Reason</label>
          <input type="text" name="reason" maxlength="300" value="{_esc(data['reason'])}"/></div>
      </div>
      <div style="display:flex;gap:.7rem;"><button class="btn" type="submit">Post reversal</button>
        <a class="btn btn-ghost" href="{url_for('stock.view_move', id=id)}">Keep the entry</a></div>
    </form></div>
""")


# =============================================================================
# REPORTS — item stock ledger, consumption by project, low stock
# =============================================================================
@stock_bp.route("/reports/ledger")
def ledger_report():
    a = request.args
    item_id = a.get("item", "")
    it = items().get(item_id)
    loc = a.get("loc", "")
    d1, d2 = a.get("date_from", ""), a.get("date_to", "")
    loc_opts = (f'<option value="">All locations</option><option value="store"{" selected" if loc == "store" else ""}>Main store</option>'
                + "".join(f'<option value="{_esc(SC.proj_loc(pid))}"{" selected" if loc == SC.proj_loc(pid) else ""}>'
                          f'{_esc(p.get("name"))}</option>' for pid, p in _sorted_projects()))
    item_opts = '<option value="">Choose a material</option>' + "".join(
        f'<option value="{_esc(i["id"])}"{" selected" if i["id"] == item_id else ""}>{_esc(i["code"])}: {_esc(i["name"])}</option>'
        for i in _sorted_items(active_only=False))
    filt = f"""
  <div class="form-section" style="padding:1rem;margin-bottom:1rem;">
    <form method="GET" action="{url_for('stock.ledger_report')}" class="st-filter">
      <div class="form-group"><label>Material</label><select name="item">{item_opts}</select></div>
      <div class="form-group"><label>Location</label><select name="loc">{loc_opts}</select></div>
      <div class="form-group"><label>From</label><input type="date" name="date_from" value="{_esc(d1)}"/></div>
      <div class="form-group"><label>To</label><input type="date" name="date_to" value="{_esc(d2)}"/></div>
      <button type="submit" class="btn btn-ghost">Show</button>
      {f'<a class="btn btn-ghost" href="{url_for("stock.ledger_report", item=item_id, loc=loc, date_from=d1, date_to=d2, export="xlsx")}">Export to Excel</a>' if it else ''}
    </form></div>"""
    if not it:
        return _shell("Item stock ledger", f"""
  <div class="page-top"><h1>Item <span>Stock Ledger</span></h1>
    <a href="{url_for('stock.overview')}" class="btn btn-ghost">&#8592; Stores</a></div>
  {filt}<div class="reg-card"><div style="padding:1rem 1.1rem;">Choose a material to see every movement, with the running balance.</div></div>""")
    rp = replay(item_id)
    lines = [r for r in rp.rows if not loc or r["loc"] == loc]
    # Running balance across the chosen locations, so "All locations" totals the company.
    opening_q = opening_v = 0.0
    shown, run_q, run_v = [], 0.0, 0.0
    for r in lines:
        # With "All locations" an issue or return shows both of its legs, and the
        # two cancel in the running total: material moved, the company did not gain any.
        dq, dv = r["qty_in"] - r["qty_out"], r["value_in"] - r["value_out"]
        run_q += dq
        run_v += dv
        d = r["move"]["date"]
        if d1 and d < d1:
            opening_q, opening_v = run_q, run_v
            continue
        if d2 and d > d2:
            continue
        shown.append((r, run_q, run_v))
    if request.args.get("export") == "xlsx":
        sheet = [["Date", "No", "Type", "Location", "Quantity in", "Quantity out", "Balance quantity",
                  "Value in", "Value out", "Balance value", "Reference", "Logged by"]]
        sheet.append([d1 or "", "", "Opening balance", "", None, None, round(opening_q, 3), None, None,
                      round(opening_v, 2), "", ""])
        for r, q, v in shown:
            m = r["move"]
            sheet.append([m["date"], m["no"], KIND_LABEL.get(m["kind"]), _loc_label(r["loc"]),
                          r["qty_in"] or None, r["qty_out"] or None, round(q, 3),
                          round(r["value_in"], 2) or None, round(r["value_out"], 2) or None, round(v, 2),
                          m.get("ref_doc"), m.get("created_by_name")])
        return _xlsx(f"ledger-{it['code']}.xlsx", [("Ledger", sheet)])
    viz = _ledger_viz(it, loc, shown, opening_q, d1, d2)
    body = "".join(
        f'<tr><td>{_esc(r["move"]["date"])}</td>'
        f'<td class="reg-ref"><a href="{url_for("stock.view_move", id=r["move"]["id"])}">{_esc(r["move"]["no"])}</a></td>'
        f'<td>{_esc(KIND_LABEL.get(r["move"]["kind"]))}</td><td>{_esc(_loc_label(r["loc"]))}</td>'
        f'<td class="num">{_esc(_q(r["qty_in"])) if r["qty_in"] else ""}</td>'
        f'<td class="num">{_esc(_q(r["qty_out"])) if r["qty_out"] else ""}</td>'
        f'<td class="num"><b>{_esc(_q(q))}</b></td><td class="num">{_money(v)}</td>'
        f'<td>{_esc(r["move"].get("created_by_name"))}</td></tr>'
        for r, q, v in shown)
    scope = _loc_label(loc) if loc else "All locations (store plus every project site)"
    return _shell("Item stock ledger", f"""
  <div class="page-top"><h1>Item <span>Stock Ledger</span></h1>
    <a href="{url_for('stock.overview')}" class="btn btn-ghost">&#8592; Stores</a></div>
  {filt}
  {viz}
  <div class="reg-card"><div class="reg-head"><span class="reg-title">{_esc(it['code'])}: {_esc(it['name'])} ({_esc(it['unit'])})</span>
    <span class="reg-note">{_esc(scope)}. Opening balance {_esc(_q(opening_q))} {_esc(it['unit'])}, {_money(opening_v)}.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr><th>Date</th><th>No</th><th>Type</th><th>Location</th>
      <th class="num">In</th><th class="num">Out</th><th class="num">Balance</th><th class="num">Balance value</th>
      <th>Logged by</th></tr></thead>
      <tbody>{body or '<tr><td colspan="9">No movements in this range.</td></tr>'}</tbody></table></div></div>
""")


def _ledger_viz(it: dict, loc: str, shown: list, opening_q: float, d1: str, d2: str) -> str:
    """The day-by-day picture of one material: closing balance each day, and what
    came in and went out each day. Days with no movement carry the balance forward."""
    if not shown:
        return ""
    first = d1 or shown[0][0]["move"]["date"]
    last = d2 or max(shown[-1][0]["move"]["date"], _today())
    days = days_between(first, last, cap=120)
    if not days:
        return ""
    close, qin, qout = {}, {d: 0.0 for d in days}, {d: 0.0 for d in days}
    for r, q, _v in shown:
        d = r["move"]["date"]
        close[d] = q
        if d in qin:
            qin[d] += r["qty_in"]
            qout[d] += r["qty_out"]
    # The balance on the first charted day, from everything dated before it.
    run = opening_q
    for r, q, _v in shown:
        if r["move"]["date"] < days[0]:
            run = q
    series = []
    for d in days:
        run = close.get(d, run)
        series.append(round(run, 3))
    unit = it.get("unit") or ""
    guide = None
    if loc == SC.STORE_LOC and float(it.get("reorder_level") or 0):
        guide = (float(it["reorder_level"]), f"reorder level {_q(it['reorder_level'])} {unit}")
    where = _loc_label(loc) if loc else "all locations"
    bal = V.line_by_day(days, series, unit=unit, guide=guide)
    flow = V.bars_by_day(days, [("In", V.KIND_COLOUR["inward"], [qin[d] for d in days]),
                                ("Out", V.KIND_COLOUR["consume"], [qout[d] for d in days])],
                         fmt=V.compact_num, tip_fmt=lambda v: f"{_q(v)} {unit}")
    return ('<div class="viz-grid">'
            + V.card(f"Balance each day ({unit})", bal, note=f"closing balance, {where}", wide=True)
            + V.card(f"In and out each day ({unit})", flow, note="quantity", wide=True)
            + '</div>')


def consumption_rows(project_id: str = "", date_from: str = "", date_to: str = "") -> list:
    """[(project id, item, qty, value, entries)] net of reversals, for the range."""
    rp = replay()
    by_id = {m["id"]: m for m in moves()}
    agg = {}
    for m in moves():
        base, sign = m, 1
        if m.get("kind") == "reversal":
            base, sign = by_id.get(m.get("reverses")) or {}, -1
        if base.get("kind") != "consume":
            continue
        pid = base.get("project_id", "")
        if project_id and pid != project_id:
            continue
        d = m.get("date", "")
        if (date_from and d < date_from) or (date_to and d > date_to):
            continue
        k = (pid, m["item_id"])
        a = agg.setdefault(k, [0.0, 0.0, 0])
        a[0] += sign * float(m["qty"])
        a[1] += sign * rp.values.get(m["id"], 0.0)
        a[2] += sign
    out = []
    for (pid, iid), (q, v, n) in agg.items():
        it = items().get(iid) or {"code": "", "name": "Unknown item", "unit": ""}
        if abs(q) > SC.EPS:
            out.append((pid, it, q, v, n))
    return sorted(out, key=lambda t: (_project_name(t[0]), t[1].get("code", "")))


@stock_bp.route("/reports/consumption")
def consumption_report():
    a = request.args
    pid, d1, d2 = a.get("project", ""), a.get("date_from", ""), a.get("date_to", "")
    rows = consumption_rows(pid, d1, d2)
    if a.get("export") == "xlsx":
        sheet = [["Project", "Item code", "Item", "Unit", "Quantity consumed", "Value at cost", "Entries"]]
        sheet += [[_project_name(p), it["code"], it["name"], it["unit"], round(q, 3), round(v, 2), n]
                  for p, it, q, v, n in rows]
        detail = [["Date", "No", "Project", "Item code", "Item", "Quantity", "Unit", "Logged by",
                   "Logged at", "Remarks", "Status"]]
        rev = reversed_ids()
        for m in sorted(moves(), key=SC.order_key):
            if m.get("kind") != "consume" or (pid and m.get("project_id") != pid):
                continue
            if (d1 and m["date"] < d1) or (d2 and m["date"] > d2):
                continue
            detail.append([m["date"], m["no"], m.get("project_name"), m["item_code"], m["item_name"],
                           m["qty"], m["unit"], m.get("created_by_name"), m.get("created_at"),
                           m.get("remarks"), f"Reversed by {rev[m['id']]['no']}" if m["id"] in rev else ""])
        return _xlsx("consumption-by-project.xlsx", [("By project", sheet), ("Entries", detail)])
    total = sum(v for _p, _i, _q2, v, _n in rows)
    body = "".join(
        f'<tr><td>{_esc(_project_name(p))}</td><td class="reg-ref">{_esc(it["code"])}</td><td>{_esc(it["name"])}</td>'
        f'<td class="num">{_esc(_q(q))} {_esc(it["unit"])}</td><td class="num">{_money(v)}</td>'
        f'<td class="num">{n}</td></tr>' for p, it, q, v, n in rows)
    return _shell("Consumption by project", f"""
  <div class="page-top"><h1>Consumption <span>by Project</span></h1>
    <a href="{url_for('stock.overview')}" class="btn btn-ghost">&#8592; Stores</a></div>
  {_filter_form(url_for('stock.consumption_report'), a, kinds=False, item=False)}
  <div class="reg-card"><div class="reg-head"><span class="reg-title">Material used at site</span>
    <span class="reg-note">{_esc(d1 or 'the start')} to {_esc(d2 or 'today')}, net of reversals, valued at average cost.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr><th>Project</th><th>Code</th><th>Item</th>
      <th class="num">Consumed</th><th class="num">Value at cost</th><th class="num">Entries</th></tr></thead>
      <tbody>{body or '<tr><td colspan="6">No consumption in this range.</td></tr>'}</tbody>
      <tfoot><tr><td colspan="4" style="text-align:right;">Total</td><td class="num">{_money(total)}</td><td></td></tr></tfoot>
    </table></div></div>
""")


@stock_bp.route("/reports/low-stock")
def low_report():
    rp = replay()
    today = _today()
    low = low_stock(rp.balances)
    data = []
    for it, q in low:
        rate = issue_rate(it["id"], today)
        cover = days_cover(q, rate)
        avg = SC.avg_cost(rp.balances.get((it["id"], SC.STORE_LOC)) or {})
        last_in = max((m for m in moves() if m.get("item_id") == it["id"] and m.get("kind") == "inward"),
                      key=SC.order_key, default=None)
        data.append((it, q, rate, cover, avg, last_in))
    if request.args.get("export") == "xlsx":
        sheet = [["Item code", "Item", "Unit", "In store", "Reorder level", "Shortfall to level",
                  "Average daily issue (30 days)", "Days of cover", "Average cost", "Last supplier",
                  "Last received"]]
        for it, q, rate, cover, avg, last in data:
            sheet.append([it["code"], it["name"], it["unit"], round(q, 3), it.get("reorder_level"),
                          round(max(0.0, float(it.get("reorder_level") or 0) - q), 3), round(rate, 3),
                          None if cover is None else round(cover, 1), round(avg, 2),
                          (last or {}).get("supplier"), (last or {}).get("date")])
        return _xlsx("low-stock.xlsx", [("Low stock", sheet)])
    body = "".join(
        f'<tr><td class="reg-ref">{_esc(it["code"])}</td><td>{_esc(it["name"])}</td>'
        f'<td class="num">{_esc(_q(q))} {_esc(it["unit"])}</td><td class="num">{_esc(_q(it.get("reorder_level")))}</td>'
        f'<td class="num">{_esc(_q(rate))}</td><td class="num">{"-" if cover is None else _esc(f"{cover:.0f}")}</td>'
        f'<td>{_esc((last or {}).get("supplier"))}<span class="reg-sub-line">{_esc((last or {}).get("date"))}</span></td>'
        f'<td class="reg-acts">' + (f'<a class="reg-open" href="{url_for("stock.receive_material", item=it["id"])}">Receive</a>'
                                    if _can("stock.receive_material") else "") + '</td></tr>'
        for it, q, rate, cover, avg, last in data)
    return _shell("Low-stock report", f"""
  <div class="page-top"><h1>Low-stock <span>Report</span></h1>
    <div style="display:flex;gap:.6rem;"><a class="btn btn-ghost" href="{url_for('stock.low_report', export='xlsx')}">Export to Excel</a>
    <a href="{url_for('stock.overview')}" class="btn btn-ghost">&#8592; Stores</a></div></div>
  <div class="reg-card"><div class="reg-head"><span class="reg-title">{len(data)} item{'' if len(data) == 1 else 's'} to restock</span>
    <span class="reg-note">Store stock at or below the reorder level. Days of cover uses the average daily issue over the last {COVER_WINDOW_DAYS} days.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr><th>Code</th><th>Item</th><th class="num">In store</th>
      <th class="num">Reorder level</th><th class="num">Issued per day</th><th class="num">Days of cover</th>
      <th>Last supplier</th><th class="reg-acts">Action</th></tr></thead>
      <tbody>{body or '<tr><td colspan="8">Every item is above its reorder level.</td></tr>'}</tbody></table></div></div>
""")


# =============================================================================
# THE PROJECT VIEW — BOQ planned vs issued vs consumed
# =============================================================================
def current_boqs(project_id: str) -> list:
    """The project's BOQs that no later revision supersedes."""
    boqs = STORE.get("boqs") or {}
    superseded = {b.get("supersedes") for b in boqs.values() if b.get("supersedes")}
    return sorted((b for bid, b in boqs.items() if b.get("project_id") == project_id
                   and bid not in superseded), key=lambda b: b.get("ref") or "")


def _chain(bid: str) -> list:
    """This BOQ and every revision it supersedes, newest first."""
    boqs, out, seen = STORE.get("boqs") or {}, [], set()
    while bid and bid in boqs and bid not in seen:
        seen.add(bid)
        out.append(bid)
        bid = boqs[bid].get("supersedes") or ""
    return out


def mapping_for(bid: str) -> dict:
    """{line_id: item_id} for a BOQ, reading back through its revision chain so a
    revision keeps the mapping its earlier revision was given (line ids survive)."""
    out = {}
    for b in reversed(_chain(bid)):
        out.update((maps().get(b) or {}).get("lines") or {})
    return {k: v for k, v in out.items() if v}


def same_unit(a, b) -> bool:
    """True when a BOQ line's unit and a material's unit are the same unit,
    ignoring case, spaces and full stops ("Nos." == "nos", "Mtr" == "MTR")."""
    norm = lambda u: "".join(ch for ch in str(u or "").lower() if ch.isalnum())
    return bool(norm(a)) and norm(a) == norm(b)


def planned_vs_actual(project_id: str) -> dict:
    """
    {"rows": [{item, planned, issued, consumed, at_site, status}],
     "unmapped": [(boq, line)], "boqs": [...]}. Planned is the sum of mapped
    BOQ line quantities over the project's current BOQs; issued is net of
    returns and reversals; consumed is net of reversals.
    """
    planned, unmapped, boqs = {}, [], current_boqs(project_id)
    for b in boqs:
        mp = mapping_for(b["id"])
        for li in b.get("line_items") or []:
            if li.get("is_header") or not float(li.get("total_qty") or 0):
                continue
            iid = mp.get(li.get("line_id"))
            if iid and iid in items():
                planned[iid] = planned.get(iid, 0.0) + float(li.get("total_qty") or 0)
            elif float(li.get("supply_rate") or li.get("supply_base_rate") or 0):
                unmapped.append((b, li))
    bals = replay().balances
    seen = set(planned)
    for m in moves():
        o = (STORE.get(MOVES) or {}).get(m.get("reverses")) if m.get("kind") == "reversal" else m
        if (o or {}).get("project_id") == project_id:
            seen.add(m["item_id"])
    rows = []
    for iid in seen:
        it = items().get(iid)
        if not it:
            continue
        n = SC.net_by_kind(moves(), item_id=iid, project_id=project_id)
        issued, consumed = n["issue"] - n["return"], n["consume"]
        at_site = (bals.get((iid, SC.proj_loc(project_id))) or {}).get("qty", 0.0)
        p = planned.get(iid)
        if p is None:
            status = "not_in_boq"
        elif consumed > p + SC.EPS:
            status = "over_used"
        elif issued > p + SC.EPS:
            status = "over_issued"
        else:
            status = "within"
        rows.append({"item": it, "planned": p, "issued": issued, "consumed": consumed,
                     "at_site": at_site, "status": status})
    rows.sort(key=lambda r: (r["item"].get("category") or "", r["item"]["code"]))
    return {"rows": rows, "unmapped": unmapped, "boqs": boqs}


STATUS_CHIP = {"within": '<span class="st-chip st-ok">Within plan</span>',
               "over_issued": '<span class="st-chip st-low">Issued above plan</span>',
               "over_used": '<span class="st-chip st-over">Used above plan</span>',
               "not_in_boq": '<span class="st-chip st-none">Not mapped to the BOQ</span>'}


def _project_viz(pid: str, pv: dict) -> str:
    """Issued and used against plan per material, the daily consumption at this
    site, and its most used materials."""
    plan_rows = []
    for r in pv["rows"]:
        plan = r["planned"]
        if not plan:
            continue
        it = r["item"]
        used_pct = r["consumed"] / plan * 100
        issued_pct = r["issued"] / plan * 100
        colour = {"over_used": V.RED, "over_issued": V.AMBER}.get(r["status"], V.KIND_COLOUR["consume"])
        plan_rows.append({
            "label": it["name"], "value": min(used_pct, 150.0), "colour": colour,
            "text": f"{used_pct:.0f}% used",
            "tip": (f"{it['name']}: plan {_q(plan)} {it['unit']}, issued {_q(r['issued'])} "
                    f"({issued_pct:.0f}%), used {_q(r['consumed'])} ({used_pct:.0f}%), "
                    f"at site {_q(r['at_site'])}")})
    plan_rows.sort(key=lambda x: -x["value"])
    top = max([100.0] + [x["value"] for x in plan_rows])
    plan_chart = V.hbars(plan_rows[:12], max_value=top, marker=(100, "BOQ plan"),
                         empty_msg="No BOQ line is mapped to a material yet, so there is no plan to compare against.")
    window = day_list(_today(), CHART_DAYS)
    rp = replay()
    return ('<div class="viz-grid">'
            + V.card("Used against BOQ plan", plan_chart, note="hover a bar for issued and at-site figures")
            + V.card(f"Most used here, last {CHART_DAYS} days", _top_used_chart(window, pid),
                     note="consumption at cost")
            + V.card(f"Daily movement at this site, last {CHART_DAYS} days",
                     _flow_chart(window, rp, project_id=pid, kinds=("issue", "consume", "return")),
                     note="value at cost per day", wide=True)
            + '</div>')


@stock_bp.route("/project/<pid>")
def project_view(pid: str):
    p = projects().get(pid)
    if not p:
        return redirect(url_for("stock.overview", msg="Project not found.", type="error"))
    pv = planned_vs_actual(pid)
    body = []
    for r in pv["rows"]:
        it, plan = r["item"], r["planned"]
        pct = "-" if not plan else f'{r["issued"] / plan * 100:.0f}%'
        body.append(
            f'<tr><td class="reg-ref">{_esc(it["code"])}</td><td class="st-name">{_esc(it["name"])}</td><td>{_esc(it["unit"])}</td>'
            f'<td class="num">{"-" if plan is None else _esc(_q(plan))}</td>'
            f'<td class="num">{_esc(_q(r["issued"]))}</td><td class="num">{_esc(pct)}</td>'
            f'<td class="num">{_esc(_q(r["consumed"]))}</td><td class="num">{_esc(_q(r["at_site"]))}</td>'
            f'<td>{STATUS_CHIP[r["status"]]}</td></tr>')
    boq_rows = "".join(
        f'<tr><td class="reg-ref">{_esc(b.get("ref"))}</td><td>Rev {_esc(b.get("rev_no", 0))}</td>'
        f'<td class="num">{sum(1 for li in b.get("line_items") or [] if li.get("line_id") in mapping_for(b["id"]))}</td>'
        f'<td class="num">{sum(1 for bb, _li in pv["unmapped"] if bb["id"] == b["id"])}</td>'
        f'<td class="reg-acts">' + (f'<a class="reg-open" href="{url_for("stock.map_boq", bid=b["id"])}">Map lines</a>'
                                    if _can("stock.map_boq") else "") + '</td></tr>'
        for b in pv["boqs"])
    urls = form_urls(project=pid)
    acts = " ".join(f'<a class="btn{"" if i == 0 else " btn-ghost"}" href="{urls[k]}">{lbl}</a>'
                    for i, (k, lbl) in enumerate([("consume", "Log consumption"),
                                                  ("issue", "Issue to this project"),
                                                  ("return", "Return to store")])
                    if _can(FORM_ENDPOINT[k]))
    over = sum(1 for r in pv["rows"] if r["status"] in ("over_used", "over_issued"))
    viz = _project_viz(pid, pv)
    return _shell(f"Materials: {p.get('name')}", f"""
  <div class="page-top"><h1>Project <span>Materials</span></h1>
    <a href="{url_for('stock.overview')}" class="btn btn-ghost">&#8592; Stores</a></div>
  {_flash()}
  <p style="font-size:1rem;font-weight:600;margin:-.4rem 0 1rem;">{_esc(p.get('name'))}</p>
  <div class="st-acts">{acts}
    <a class="btn btn-ghost" href="{url_for('stock.consumption_report', project=pid)}">Consumption report</a></div>
  {viz}
  <div class="reg-card"><div class="reg-head"><span class="reg-title">Planned vs issued vs consumed</span>
    <span class="reg-note">Planned comes from BOQ lines mapped to a material. {over} item{'' if over == 1 else 's'} above plan.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr><th>Code</th><th>Item</th><th>Unit</th>
      <th class="num">Planned (BOQ)</th><th class="num">Issued</th><th class="num">Issued vs plan</th>
      <th class="num">Consumed</th><th class="num">At site now</th><th>Status</th></tr></thead>
      <tbody>{"".join(body) or '<tr><td colspan="9">No material issued and no BOQ line mapped yet.</td></tr>'}</tbody></table></div></div>
  <div class="reg-card"><div class="reg-head"><span class="reg-title">BOQ line mapping</span>
    <span class="reg-note">BOQ lines are free text, so each line is mapped to a material by hand. Nothing is matched automatically.</span></div>
    <div class="reg-scroll"><table class="reg-table"><thead><tr><th>BOQ</th><th>Revision</th>
      <th class="num">Lines mapped</th><th class="num">Supply lines not mapped</th><th class="reg-acts">Action</th></tr></thead>
      <tbody>{boq_rows or '<tr><td colspan="5">This project has no BOQ.</td></tr>'}</tbody></table></div></div>
""")


@stock_bp.route("/boq/<bid>/map", methods=["GET", "POST"])
def map_boq(bid: str):
    b = (STORE.get("boqs") or {}).get(bid)
    if not b:
        return redirect(url_for("stock.overview", msg="BOQ not found.", type="error"))
    current = mapping_for(bid)
    lines = [li for li in b.get("line_items") or [] if not li.get("is_header") and li.get("line_id")]
    error = ""
    if request.method == "POST":
        new, clash = {}, []
        for li in lines:
            v = str(request.form.get(f"map_{li['line_id']}") or "").strip()
            if v and v not in items():
                v = ""
            if v and not same_unit(li.get("unit"), items()[v].get("unit")):
                clash.append(f"{li.get('section')}-{li.get('item_no')} ({li.get('unit') or 'no unit'} "
                             f"against {items()[v].get('unit')})")
            new[li["line_id"]] = v
        if clash:
            # Planned and issued are compared quantity for quantity, so a line
            # and its material must count in the same unit. Nothing is saved.
            current, error = new, ("Not saved. These lines are counted in a different unit from the "
                                   "material chosen, so planned and issued could not be compared: "
                                   + _esc("; ".join(clash)) + ".")
    if request.method == "POST" and not error:
        u = _user()
        rec = maps().setdefault(bid, {"id": bid, "boq_id": bid, "lines": {}})
        rec["lines"] = new
        rec.update(updated_by=u.get("id", ""), updated_by_name=u.get("display_name") or u.get("username", ""),
                   updated_at=_now())
        n = sum(1 for v in new.values() if v)
        target = url_for("stock.project_view", pid=b["project_id"]) if b.get("project_id") in projects() \
            else url_for("stock.overview")
        return redirect(f"{target}?msg={n}%20BOQ%20lines%20mapped.&type=success")
    opts = lambda sel: '<option value="">Not mapped</option>' + "".join(
        f'<option value="{_esc(it["id"])}"{" selected" if it["id"] == sel else ""}>'
        f'{_esc(it["code"])}: {_esc(it["name"])} ({_esc(it["unit"])})</option>' for it in _sorted_items())
    body = "".join(
        f'<tr><td class="reg-ref">{_esc(li.get("section"))}-{_esc(li.get("item_no"))}</td>'
        f'<td>{_esc(str(li.get("description") or "")[:140])}</td>'
        f'<td class="num">{_esc(_q(li.get("total_qty") or 0))} {_esc(li.get("unit"))}</td>'
        f'<td><select name="map_{_esc(li["line_id"])}">{opts(current.get(li["line_id"], ""))}</select></td></tr>'
        for li in lines)
    return _shell("Map BOQ lines", f"""
  <div class="page-top"><h1>Map <span>BOQ Lines</span></h1>
    <a href="{url_for('stock.project_view', pid=b.get('project_id'))if b.get('project_id') in projects() else url_for('stock.overview')}" class="btn btn-ghost">&#8592; Back</a></div>
  <div class="form-section"><div class="section-title">{_esc(b.get('ref'))}, revision {_esc(b.get('rev_no', 0))}: {_esc(b.get('project_name'))}</div>
    <p class="st-hint">Choose the material each BOQ line is supplied from. Leave installation, services
      and lines with no matching material as "Not mapped". A line and its material must use the same
      unit. A later revision of this BOQ keeps these choices.</p></div>
  {_alert(error)}
  <form method="POST" action="{url_for('stock.map_boq', bid=bid)}">
    <div class="reg-card"><div class="reg-scroll"><table class="reg-table"><thead><tr><th>Item no</th>
      <th>BOQ description</th><th class="num">BOQ quantity</th><th>Material</th></tr></thead>
      <tbody>{body or '<tr><td colspan="4">This BOQ has no lines.</td></tr>'}</tbody></table></div></div>
    <div style="display:flex;gap:.7rem;"><button class="btn" type="submit">Save mapping</button></div>
  </form>
""")
