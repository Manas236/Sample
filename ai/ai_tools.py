"""
ai/ai_tools.py — the READ-ONLY tools the assistant may call, grouped by area.

Every tool is a thin wrapper over the app's own query functions — `pnl.figures`,
`ra.outstanding_of`, `stock.replay`, `attendance.cost_of` — so no figure is
computed twice in two places that could drift. Where no query function exists
the tool reads STORE directly, read-only, the way `pnl.py` and `series.py` do.

Rules every tool keeps:

* **Nothing here writes STORE.** Not a field, not a flag.
* **A permission per tool**, checked against the asking user before it runs
  (`run()`), the same permission the matching screen needs. A Director holds
  them all; a role that may not open the screen may not ask about it either.
* **Document numbers on every row**, so every answer can be checked against
  the document it came from.
* **At most `MAX_ROWS` rows**, with the true count in `total_rows`.
* **A `headline`**: one sentence built HERE, in Python, from the same figures.
  The model may quote it as is. Amounts in it are Indian-grouped rupees
  ("Rs 21,69,996"), and the same strings appear in the rows, so a model that
  copies a figure copies one that `ground.py` can find.

⚠ **`attendance.py` is imported here, inside function bodies only.** It is the
  second consumer of that module (after `projectview.py`), and like the first it
  takes the module's own answers — `cost_of()` and `labour_cost_for_project()` —
  and never re-implements a wage. `tests/test_attendance.py` names this module
  in its allowlist with that reason.
"""

import datetime
from collections import namedtuple

from store import STORE

MAX_ROWS = 50

Tool = namedtuple("Tool", "name description params perm fn")


# =============================================================================
# SMALL HELPERS
# =============================================================================

def _f(v) -> float:
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _indian(n: int) -> str:
    sign, s = ("-", str(-n)) if n < 0 else ("", str(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        s = ",".join(([head] if head else []) + groups + [tail])
    return sign + s


def rs(v) -> str:
    """Whole rupees, Indian grouping, plain text: 'Rs 21,69,996'."""
    return "Rs " + _indian(int(round(_f(v))))


def qty(v) -> str:
    v = _f(v)
    return str(int(v)) if abs(v - round(v)) < 1e-9 else f"{v:.2f}".rstrip("0").rstrip(".")


def pct(part, whole):
    return round(100.0 * _f(part) / _f(whole), 1) if _f(whole) else None


def _words(s: str) -> list:
    return [w for w in "".join(c.lower() if c.isalnum() else " " for c in str(s or "")).split() if w]


def _matches(text: str, query: str) -> bool:
    hay = " ".join(_words(text))
    return all(w in hay for w in _words(query))


def _cap(rows: list) -> dict:
    return {"rows": rows[:MAX_ROWS], "total_rows": len(rows),
            "truncated": len(rows) > MAX_ROWS}


def _projects() -> dict:
    return STORE.get("projects") or {}


def find_project(query: str):
    """(project, None) on one match; (None, error dict) otherwise."""
    projs = list(_projects().values())
    if not query:
        return None, {"error": "Which project? Give part of its name.",
                      "projects": [p.get("name") for p in projs][:MAX_ROWS]}
    hits = [p for p in projs if _matches(f"{p.get('name')} {p.get('client')}", query)]
    if len(hits) == 1:
        return hits[0], None
    exact = [p for p in hits if str(p.get("name") or "").lower() == query.lower()]
    if len(exact) == 1:
        return exact[0], None
    if not hits:
        return None, {"error": f"No project matches '{query}'.",
                      "projects": [p.get("name") for p in projs][:MAX_ROWS]}
    return None, {"error": f"Several projects match '{query}'. Which one?",
                  "projects": [p.get("name") for p in hits][:MAX_ROWS]}


def _month_ok(date: str, month: str) -> bool:
    return not month or str(date or "").startswith(month)


def _today() -> str:
    return datetime.date.today().isoformat()


def _days_since(d: str):
    try:
        return (datetime.date.today() - datetime.date.fromisoformat(str(d)[:10])).days
    except ValueError:
        return None


# =============================================================================
# PROJECTS
# =============================================================================

def _labour_for(project_id: str, user_perms: set):
    """Labour for the P&L only for a user who may see wages (B4), else None."""
    if "attendance.view" not in user_perms:
        return None
    import attendance as AT
    import settings as S
    return AT.labour_cost_for_project(project_id, S.ot_multiplier())


def list_projects(perms, **_):
    import pnl
    rows = []
    for p in sorted(_projects().values(), key=lambda p: str(p.get("name") or "")):
        contract = sum(pnl.plan_of(b)[0] for b in pnl.current_revisions(p["id"]))
        rows.append({"project": p.get("name"), "client": p.get("client"),
                     "site": p.get("site_address"), "contract_value": rs(contract)})
    out = _cap(rows)
    out["headline"] = f"{len(rows)} projects."
    return out


def project_pnl(perms, project: str = "", **_):
    import pnl
    p, err = find_project(project)
    if err:
        return err
    labour = _labour_for(p["id"], perms)
    f = pnl.figures(p["id"], labour=labour)
    lab = "not shown to your role" if f["labour"] is None else rs(f["labour"])
    row = {
        "project": p.get("name"), "client": p.get("client"),
        "boq_revisions_counted": [f"{b.get('ref')} rev {b.get('rev_no')}" for b in f["revisions"]],
        "contract_value": rs(f["contract"]), "planned_cost": rs(f["planned_cost"]),
        "planned_margin": rs(f["planned_margin"]), "planned_margin_pct": f["planned_margin_pct"],
        "billed_issued_ra_excl_gst": rs(f["billed"]), "billed_pct_of_contract": f["billed_pct"],
        "billed_incl_gst": rs(f["billed_gross"]), "received": rs(f["received"]),
        "outstanding": rs(f["outstanding"]),
        "draft_ra_bills": f["bills_draft"], "draft_ra_value": rs(f["draft_value"]),
        "purchase_orders_committed": rs(f["committed"]), "expenses": rs(f["charges"]),
        "labour": lab, "actual_cost": rs(f["actual_cost"]),
        "actual_margin": rs(f["actual_margin"]), "actual_margin_pct": f["actual_margin_pct"],
    }
    note = "" if f["labour"] is not None else " Actual cost EXCLUDES labour (not shown to your role)."
    return {"rows": [row], "total_rows": 1, "truncated": False,
            "notes": "All figures exclude GST except billed_incl_gst, received and outstanding.",
            "headline": (f"{p.get('name')}: contract {rs(f['contract'])}, billed {rs(f['billed'])}"
                         f" ({f['billed_pct']}% of contract), received {rs(f['received'])},"
                         f" outstanding {rs(f['outstanding'])}. Actual cost {rs(f['actual_cost'])}"
                         f" (POs {rs(f['committed'])}, expenses {rs(f['charges'])}, labour {lab}),"
                         f" actual margin {rs(f['actual_margin'])}"
                         f" ({f['actual_margin_pct']}% of billed). Planned margin"
                         f" {rs(f['planned_margin'])} ({f['planned_margin_pct']}%).{note}")}


def all_projects_pnl(perms, **_):
    import pnl
    rows = []
    for p in _projects().values():
        f = pnl.figures(p["id"], labour=_labour_for(p["id"], perms))
        rows.append({"project": p.get("name"), "contract_value": rs(f["contract"]),
                     "billed": rs(f["billed"]), "outstanding": rs(f["outstanding"]),
                     "actual_cost": rs(f["actual_cost"]), "actual_margin": rs(f["actual_margin"]),
                     "actual_margin_pct": f["actual_margin_pct"],
                     "planned_margin_pct": f["planned_margin_pct"],
                     "_m": f["actual_margin"]})
    rows.sort(key=lambda r: -r["_m"])
    for r in rows:
        r.pop("_m")
    out = _cap(rows)
    out["notes"] = "Sorted by actual margin, highest first. Figures exclude GST except outstanding."
    out["headline"] = (f"{len(rows)} projects; highest actual margin: {rows[0]['project']} "
                       f"({rows[0]['actual_margin']})." if rows else "No projects.")
    return out


# =============================================================================
# BILLING — RA bills, receipts, money owed to us
# =============================================================================

def _bill_rows(bills):
    import ra
    rows = []
    for b in bills:
        rows.append({"ra_bill": b.get("ref"), "tax_invoice_no": b.get("tax_invoice_ref"),
                     "date": b.get("date"), "status": b.get("status"),
                     "leg": b.get("leg"), "project": b.get("project_name"),
                     "client": b.get("account_name"), "boq": b.get("boq_ref"),
                     "bill_total_incl_gst": rs(b.get("grand_total")),
                     "received": rs(ra.received_against(b["id"])),
                     "written_off": rs(ra.written_off_against(b["id"])),
                     "outstanding": rs(ra.outstanding_of(b)),
                     "days_since_bill": _days_since(b.get("date")),
                     "_out": ra.outstanding_of(b)})
    return rows


def _bills(client="", project=""):
    return [b for b in (STORE.get("ra_bills") or {}).values()
            if _matches(b.get("account_name"), client) and _matches(b.get("project_name"), project)]


def outstanding_bills(perms, client: str = "", project: str = "", **_):
    issued = [b for b in _bills(client, project) if b.get("status") == "issued"]
    rows = [r for r in _bill_rows(issued) if abs(r["_out"]) >= 1]
    total = sum(r.pop("_out") for r in rows)
    rows.sort(key=lambda r: -(r["days_since_bill"] or 0))
    out = _cap(rows)
    out["total_outstanding"] = rs(total)
    out["notes"] = "Issued RA bills only; drafts are not owed yet. Oldest first."
    out["headline"] = (f"{len(rows)} issued RA bills have money outstanding, "
                       f"{rs(total)} in total." if rows else "Nothing is outstanding on any issued RA bill.")
    return out


def receivables_by_client(perms, **_):
    import ra
    agg = {}
    for b in (STORE.get("ra_bills") or {}).values():
        if b.get("status") != "issued":
            continue
        a = agg.setdefault(b.get("account_name") or "(no client)", [0.0, 0.0, 0])
        a[0] += _f(b.get("grand_total"))
        a[1] += ra.outstanding_of(b)
        a[2] += 1
    rows = [{"client": c, "issued_bills": n, "billed_incl_gst": rs(t), "outstanding": rs(o), "_o": o}
            for c, (t, o, n) in agg.items()]
    rows.sort(key=lambda r: -r["_o"])
    total = sum(r.pop("_o") for r in rows)
    out = _cap(rows)
    out["total_outstanding"] = rs(total)
    out["headline"] = f"{rs(total)} outstanding across {len(rows)} clients."
    return out


def list_ra_bills(perms, status: str = "", project: str = "", **_):
    bills = [b for b in _bills("", project) if not status or b.get("status") == status.lower()]
    rows = _bill_rows(sorted(bills, key=lambda b: str(b.get("date") or "")))
    for r in rows:
        r.pop("_out")
    out = _cap(rows)
    by = {}
    for b in bills:
        by[b.get("status")] = by.get(b.get("status"), 0) + 1
    out["count_by_status"] = by
    out["headline"] = f"{len(rows)} RA bills (" + ", ".join(f"{v} {k}" for k, v in by.items()) + ")."
    return out


def list_receipts(perms, date_from: str = "", date_to: str = "", client: str = "", **_):
    recs = [r for r in (STORE.get("receipts") or {}).values()
            if _matches(r.get("account_name"), client)
            and (not date_from or str(r.get("date")) >= date_from)
            and (not date_to or str(r.get("date")) <= date_to)]
    recs.sort(key=lambda r: str(r.get("date") or ""))
    rows = [{"receipt": r.get("ref"), "date": r.get("date"), "against_ra_bill": r.get("ra_ref"),
             "client": r.get("account_name"), "project": r.get("project_name"),
             "amount": rs(r.get("amount")), "written_off": rs(r.get("write_off")),
             "mode": r.get("mode"), "instrument_ref": r.get("instrument_ref")} for r in recs]
    total = sum(_f(r.get("amount")) for r in recs)
    out = _cap(rows)
    out["total_received"] = rs(total)
    out["headline"] = f"{len(rows)} receipts, {rs(total)} received."
    return out


# =============================================================================
# BOQ
# =============================================================================

def _tips():
    boqs = STORE.get("boqs") or {}
    superseded = {str(b.get("supersedes") or "") for b in boqs.values()}
    return [b for b in boqs.values() if b.get("id") not in superseded]


def list_boqs(perms, project: str = "", **_):
    import pnl
    tips = [b for b in _tips() if _matches(b.get("project_name"), project)]
    tips.sort(key=lambda b: str(b.get("ref") or ""))
    rows = []
    for b in tips:
        contract, _cost = pnl.plan_of(b)
        rows.append({"boq": b.get("ref"), "revision": b.get("rev_no"), "date": b.get("date"),
                     "project": b.get("project_name"), "client": b.get("account_name"),
                     "supply_value": rs(b.get("supply_subtotal")),
                     "installation_value": rs(b.get("install_subtotal")),
                     "contract_value_excl_gst": rs(contract),
                     "lines": sum(1 for li in b.get("line_items") or [] if not li.get("is_header"))})
    out = _cap(rows)
    out["notes"] = "Current revision of each BOQ only; superseded revisions are never counted."
    out["headline"] = f"{len(rows)} current BOQs."
    return out


def boq_billing_status(perms, boq: str = "", **_):
    import pnl
    import ra
    tips = [b for b in _tips() if _matches(f"{b.get('ref')} {b.get('project_name')}", boq)]
    if not boq or not tips:
        return {"error": "Which BOQ? Give its number or project.",
                "boqs": [f"{b.get('ref')} ({b.get('project_name')})" for b in _tips()][:MAX_ROWS]}
    if len(tips) > 1:
        return {"error": "Several BOQs match. Which one?",
                "boqs": [f"{b.get('ref')} ({b.get('project_name')})" for b in tips]}
    b = tips[0]
    chain = set(ra.revision_chain(b["id"]))
    bills = [r for r in (STORE.get("ra_bills") or {}).values() if r.get("boq_id") in chain]
    contract, _c = pnl.plan_of(b)
    legs = {}
    for r in bills:
        if r.get("status") != "issued":
            continue
        legs[r.get("leg")] = legs.get(r.get("leg"), 0.0) + _f(r.get("claim_subtotal"))
    billed = sum(legs.values())
    rows = [{"ra_bill": r.get("ref"), "date": r.get("date"), "leg": r.get("leg"),
             "status": r.get("status"), "claimed_excl_gst": rs(r.get("claim_subtotal"))}
            for r in sorted(bills, key=lambda r: str(r.get("date") or ""))]
    out = _cap(rows)
    out.update({"boq": b.get("ref"), "revision": b.get("rev_no"), "project": b.get("project_name"),
                "contract_value_excl_gst": rs(contract), "billed_issued_excl_gst": rs(billed),
                "billed_by_leg": {k: rs(v) for k, v in legs.items()},
                "billed_pct": pct(billed, contract), "unbilled": rs(contract - billed)})
    out["headline"] = (f"{b.get('ref')} rev {b.get('rev_no')} ({b.get('project_name')}): contract "
                       f"{rs(contract)}, billed {rs(billed)} ({pct(billed, contract)}%), "
                       f"unbilled {rs(contract - billed)}.")
    return out


# =============================================================================
# PURCHASING — POs, product inquiries, delivery challans
# =============================================================================

def list_purchase_orders(perms, vendor: str = "", project: str = "", status: str = "", **_):
    pos = [p for p in (STORE.get("purchases") or {}).values()
           if _matches(p.get("vendor_name"), vendor) and _matches(p.get("project_name"), project)
           and (not status or str(p.get("status") or "").lower() == status.lower())]
    pos.sort(key=lambda p: str(p.get("date") or ""))
    rows = [{"po": p.get("ref"), "date": p.get("date"), "vendor": p.get("vendor_name"),
             "project": p.get("project_name"), "status": p.get("status"),
             "taxable_value": rs(p.get("taxable_value") if p.get("taxable_value") is not None
                                 else p.get("subtotal")),
             "total_incl_gst": rs(p.get("grand_total"))} for p in pos]
    live = [p for p in pos if p.get("status") != "Cancelled"]
    total = sum(_f(p.get("taxable_value") if p.get("taxable_value") is not None else p.get("subtotal"))
                for p in live)
    out = _cap(rows)
    out["total_taxable_not_cancelled"] = rs(total)
    out["headline"] = f"{len(rows)} purchase orders; {rs(total)} taxable value (cancelled excluded)."
    return out


def spend_by_vendor(perms, project: str = "", **_):
    agg = {}
    for p in (STORE.get("purchases") or {}).values():
        if p.get("status") == "Cancelled" or not _matches(p.get("project_name"), project):
            continue
        a = agg.setdefault(p.get("vendor_name") or "(no vendor)", [0.0, 0])
        a[0] += _f(p.get("taxable_value") if p.get("taxable_value") is not None else p.get("subtotal"))
        a[1] += 1
    rows = sorted(({"vendor": v, "purchase_orders": n, "taxable_value": rs(t), "_t": t}
                   for v, (t, n) in agg.items()), key=lambda r: -r["_t"])
    total = sum(r.pop("_t") for r in rows)
    out = _cap(rows)
    out["total_taxable"] = rs(total)
    out["headline"] = (f"{rs(total)} across {len(rows)} vendors; largest: {rows[0]['vendor']} "
                       f"({rows[0]['taxable_value']})." if rows else "No purchase orders.")
    return out


def list_product_inquiries(perms, vendor: str = "", **_):
    pis = [p for p in (STORE.get("purchase_orders") or {}).values() if _matches(p.get("vendor_name"), vendor)]
    pis.sort(key=lambda p: str(p.get("date") or ""))
    rows = [{"product_inquiry": p.get("ref"), "date": p.get("date"), "vendor": p.get("vendor_name"),
             "project": p.get("project_name"),
             "converted_to_po": bool(p.get("converted_po_ids")),
             "lines": sum(1 for li in p.get("items") or [] if not li.get("is_header"))} for p in pis]
    out = _cap(rows)
    open_n = sum(1 for r in rows if not r["converted_to_po"])
    out["headline"] = f"{len(rows)} product inquiries, {open_n} not yet converted to a PO."
    return out


def list_delivery_challans(perms, project: str = "", **_):
    dcs = [d for d in (STORE.get("delivery_challans") or {}).values()
           if _matches(d.get("project_name"), project)]
    dcs.sort(key=lambda d: str(d.get("date") or ""))
    rows = [{"challan": d.get("ref"), "date": d.get("date"), "project": d.get("project_name"),
             "boq": d.get("boq_ref"), "dispatch_to": d.get("dispatch_to"),
             "lines": sum(1 for li in d.get("items") or [] if not li.get("is_header")),
             "notes": str(d.get("notes") or "")[:120]} for d in dcs]
    out = _cap(rows)
    out["headline"] = f"{len(rows)} delivery challans."
    return out


# =============================================================================
# STORES
# =============================================================================

def low_stock(perms, **_):
    import stock
    rows = [{"code": it.get("code"), "material": it.get("name"), "unit": it.get("unit"),
             "in_store": qty(q), "reorder_level": qty(it.get("reorder_level"))}
            for it, q in stock.low_stock()]
    out = _cap(rows)
    out["notes"] = "Main store stock at or below the reorder level, lowest cover first."
    out["headline"] = (f"{len(rows)} materials are at or below their reorder level."
                       if rows else "No material is below its reorder level.")
    return out


def stock_balance(perms, material: str = "", **_):
    import stock
    import stockcalc as SC
    bals = stock.replay().balances
    names = {pid: p.get("name") for pid, p in _projects().items()}
    rows = []
    for it in stock._sorted_items():
        if not _matches(f"{it.get('code')} {it.get('name')} {it.get('category')}", material):
            continue
        where = {}
        total_q = total_v = 0.0
        for (iid, loc), b in bals.items():
            if iid != it["id"] or abs(b["qty"]) < SC.EPS:
                continue
            label = "Main store" if loc == SC.STORE_LOC else names.get(SC.project_of(loc), loc)
            where[label] = f"{qty(b['qty'])} {it.get('unit')}"
            total_q += b["qty"]
            total_v += b["value"]
        rows.append({"code": it.get("code"), "material": it.get("name"),
                     "category": it.get("category"), "unit": it.get("unit"),
                     "total_qty": qty(total_q), "value_at_avg_cost": rs(total_v),
                     "by_location": where, "_v": total_v})
    rows.sort(key=lambda r: -r["_v"])
    total = sum(r.pop("_v") for r in rows)
    out = _cap(rows)
    out["total_value"] = rs(total)
    out["notes"] = "Quantities on hand in the main store and at each project site, valued at weighted-average cost."
    out["headline"] = f"{len(rows)} materials on hand, {rs(total)} at average cost."
    return out


def material_consumption(perms, project: str = "", date_from: str = "", date_to: str = "", **_):
    import stock
    pid = ""
    if project:
        p, err = find_project(project)
        if err:
            return err
        pid = p["id"]
    names = {k: p.get("name") for k, p in _projects().items()}
    data = stock.consumption_rows(pid, date_from, date_to)
    rows = [{"project": names.get(p, p), "code": it.get("code"), "material": it.get("name"),
             "consumed": f"{qty(q)} {it.get('unit')}", "value": rs(v), "entries": n, "_v": v}
            for p, it, q, v, n in data]
    rows.sort(key=lambda r: -r["_v"])
    total = sum(r.pop("_v") for r in rows)
    out = _cap(rows)
    out["total_value"] = rs(total)
    span = f" from {date_from or 'the start'} to {date_to or 'today'}"
    out["headline"] = f"Material consumed{span}: {len(rows)} lines, {rs(total)} at average cost."
    return out


def project_material_status(perms, project: str = "", **_):
    import stock
    p, err = find_project(project)
    if err:
        return err
    pv = stock.planned_vs_actual(p["id"])
    label = {"within": "within plan", "over_issued": "issued above plan",
             "over_used": "used above plan", "not_in_boq": "not mapped to the BOQ"}
    rows = [{"code": r["item"].get("code"), "material": r["item"].get("name"),
             "unit": r["item"].get("unit"),
             "planned": None if r["planned"] is None else qty(r["planned"]),
             "issued": qty(r["issued"]), "consumed": qty(r["consumed"]),
             "at_site": qty(r["at_site"]), "status": label[r["status"]]} for r in pv["rows"]]
    over = sum(1 for r in pv["rows"] if r["status"] in ("over_issued", "over_used"))
    out = _cap(rows)
    out["headline"] = f"{p.get('name')}: {len(rows)} materials tracked, {over} above plan."
    return out


# =============================================================================
# ATTENDANCE AND LABOUR
# =============================================================================

def _markings(project="", month=""):
    import attendance as AT
    pid = ""
    if project:
        p, err = find_project(project)
        if err:
            return None, err
        pid = p["id"]
    recs = [r for r in AT.records().values()
            if _month_ok(r.get("date"), month) and (not pid or r.get("project_id") == pid)]
    return recs, None


def labour_cost(perms, project: str = "", month: str = "", **_):
    import attendance as AT
    import settings as S
    recs, err = _markings(project, month)
    if err:
        return err
    mult = S.ot_multiplier()
    agg = {}
    refused = 0
    for r in recs:
        c = AT.cost_of(r, mult)
        key = r.get("project_name") or "(no project)"
        a = agg.setdefault(key, [0.0, 0, 0.0])
        if c.get("refused") or c.get("total") is None:
            refused += 1
            continue
        a[0] += float(c["total"])
        a[1] += 1 if r.get("status") == "present" else 0
        a[2] += _f(r.get("ot_hours")) if r.get("status") == "present" else 0.0
    rows = sorted(({"project": k, "wages": rs(v), "present_days": d, "ot_hours": qty(h), "_v": v}
                   for k, (v, d, h) in agg.items()), key=lambda r: -r["_v"])
    total = sum(r.pop("_v") for r in rows)
    out = _cap(rows)
    out["total_wages"] = rs(total)
    if refused:
        out["notes"] = f"{refused} old monthly-model markings cannot be costed and are left out."
    out["headline"] = (f"Labour cost{' for ' + month if month else ''}: {rs(total)} "
                       f"over {sum(r['present_days'] for r in rows)} present days.")
    return out


def attendance_summary(perms, month: str = "", project: str = "", **_):
    import attendance as AT
    import settings as S
    recs, err = _markings(project, month)
    if err:
        return err
    mult = S.ot_multiplier()
    agg = {}
    for r in recs:
        a = agg.setdefault((r.get("employee_name"), r.get("employee_code")), [0, 0, 0.0, 0.0])
        if r.get("status") == "present":
            a[0] += 1
            a[2] += _f(r.get("ot_hours"))
        else:
            a[1] += 1
        c = AT.cost_of(r, mult)
        if not c.get("refused") and c.get("total") is not None:
            a[3] += float(c["total"])
    rows = sorted(({"employee": n, "code": code, "present_days": p, "absent_days": ab,
                    "ot_hours": qty(h), "wages": rs(w)}
                   for (n, code), (p, ab, h, w) in agg.items()), key=lambda r: str(r["employee"]))
    out = _cap(rows)
    out["headline"] = (f"{len(rows)} workers{' in ' + month if month else ''}: "
                       f"{sum(r['present_days'] for r in rows)} present days, "
                       f"{sum(r['absent_days'] for r in rows)} absent days.")
    return out


# =============================================================================
# THE REGISTRY
# =============================================================================

def _p(**props) -> dict:
    return {"type": "object",
            "properties": {k: {"type": "string", "description": v} for k, v in props.items()}}


PROJECT_ARG = "Part of the project's name, e.g. 'Ganesh' or 'Green Valley'."
MONTH_ARG = "A month as YYYY-MM, e.g. 2026-11. Blank for all months."
DATE_ARG = "A date as YYYY-MM-DD. Blank for no limit."

TOOLS = {
    "projects": [
        Tool("list_projects", "List every project with its client, site and contract value.",
             _p(), "project.view", list_projects),
        Tool("project_pnl", "Profit and loss of ONE project: contract, billed, received, "
             "outstanding, costs (POs, expenses, labour) and margin, planned vs actual.",
             _p(project=PROJECT_ARG), "project.view", project_pnl),
        Tool("all_projects_pnl", "Profit and loss summary of ALL projects side by side, "
             "sorted by actual margin. Use for 'which project makes the most/least'.",
             _p(), "project.view", all_projects_pnl),
    ],
    "billing": [
        Tool("outstanding_bills", "Issued RA bills that still have money outstanding (owed to us), "
             "oldest first, with the total. Filter by client or project.",
             _p(client="Part of the client's name. Blank for all.", project=PROJECT_ARG),
             "ra.view", outstanding_bills),
        Tool("receivables_by_client", "Total money owed to us, grouped by client.",
             _p(), "ra.view", receivables_by_client),
        Tool("list_ra_bills", "List RA bills with status (draft, issued, cancelled), amounts "
             "and what was received.",
             _p(status="draft, issued or cancelled. Blank for all.", project=PROJECT_ARG),
             "ra.view", list_ra_bills),
        Tool("list_receipts", "Payments received from clients, with dates and totals.",
             _p(date_from=DATE_ARG, date_to=DATE_ARG, client="Part of the client's name."),
             "receipt.view", list_receipts),
    ],
    "boq": [
        Tool("list_boqs", "List the current revision of every BOQ with its value.",
             _p(project=PROJECT_ARG), "boq.view", list_boqs),
        Tool("boq_billing_status", "How much of ONE BOQ has been billed and how much is unbilled.",
             _p(boq="The BOQ number or part of the project name."), "boq.view", boq_billing_status),
    ],
    "purchasing": [
        Tool("list_purchase_orders", "List purchase orders with vendor, project, status and value.",
             _p(vendor="Part of the vendor's name.", project=PROJECT_ARG,
                status="e.g. Issued, Draft, Cancelled. Blank for all."),
             "purchase.view", list_purchase_orders),
        Tool("spend_by_vendor", "Total purchase value per vendor, largest first.",
             _p(project=PROJECT_ARG), "purchase.view", spend_by_vendor),
        Tool("list_product_inquiries", "List product inquiries (requests for price sent to "
             "suppliers) and whether each became a purchase order.",
             _p(vendor="Part of the vendor's name."), "po.view", list_product_inquiries),
        Tool("list_delivery_challans", "List delivery challans (goods dispatched to site).",
             _p(project=PROJECT_ARG), "dc.view", list_delivery_challans),
    ],
    "stores": [
        Tool("low_stock", "Materials at or below their reorder level in the main store.",
             _p(), "stock.view", low_stock),
        Tool("stock_balance", "Quantity and value of material on hand, in the store and at each site.",
             _p(material="Part of the material's name or code. Blank for all."),
             "stock.view", stock_balance),
        Tool("material_consumption", "Material consumed at sites, by project, with value.",
             _p(project=PROJECT_ARG, date_from=DATE_ARG, date_to=DATE_ARG),
             "stock.view", material_consumption),
        Tool("project_material_status", "For ONE project: material planned in the BOQ vs issued "
             "vs consumed, and what is above plan.",
             _p(project=PROJECT_ARG), "stock.view", project_material_status),
    ],
    "attendance": [
        Tool("labour_cost", "Labour cost (wages + overtime) by project, with present days.",
             _p(project=PROJECT_ARG, month=MONTH_ARG), "attendance.view", labour_cost),
        Tool("attendance_summary", "Per worker: present days, absent days, overtime hours, wages.",
             _p(month=MONTH_ARG, project=PROJECT_ARG), "attendance.view", attendance_summary),
    ],
}


def for_domain(domain: str, perms: set) -> list:
    """The tools of one area that this user may call."""
    return [t for t in TOOLS.get(domain, []) if t.perm in perms]


def schema(tools: list) -> list:
    return [{"name": t.name, "description": t.description, "parameters": t.params} for t in tools]


def run(domain: str, name: str, args: dict, perms: set) -> dict:
    """
    Run one tool by name, or explain why not. Unknown arguments are dropped;
    every value is a string, capped at 80 characters.
    """
    tool = next((t for t in TOOLS.get(domain, []) if t.name == name), None)
    if tool is None:
        return {"error": f"There is no tool called {name!r} here."}
    if tool.perm not in perms:
        return {"error": "Your role may not see this information."}
    allowed = set((tool.params.get("properties") or {}).keys())
    clean = {k: str(v)[:80].strip() for k, v in (args or {}).items()
             if k in allowed and v is not None}
    return tool.fn(perms, **clean)
