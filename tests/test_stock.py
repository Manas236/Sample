"""
Stores (stock.py) through its routes: the material master, the four movement
forms, reversals, the reports and their Excel exports, the Excel inward upload,
BOQ planned vs issued vs consumed, the dashboard panel and the permissions.

The arithmetic itself is proved in `test_stock_calc.py`; these prove it is what
the screens show and that every write path goes through it.
"""

import datetime
import io
import json
import re
import zipfile

import pytest

import auth
import stock
import stockcalc as SC
import xlsxwrite
from store import STORE
from conftest import demo_boq_id

TODAY = datetime.date.today().isoformat()
YESTERDAY = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
TOMORROW = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()


# ── helpers ─────────────────────────────────────────────────────────────────
def _user(slug):
    name = f"stk-{slug}"
    existing = auth.find_user(name)
    if existing:
        del STORE["users"][existing["id"]]
    auth.ensure_builtin_roles()
    return auth.create_user(name, f"Stk {slug}", f"pw-{name}-12345", [f"role-{slug}"],
                            created_by="stock-test")


def _as(client, slug):
    u = _user(slug)
    with client.session_transaction() as s:
        s[auth.SESSION_KEY] = u["id"]
    return u


def _project():
    return STORE["boqs"][demo_boq_id()]["project_id"]


def new_item(client, code="MOD-545", name="Mono PERC module 545 Wp", unit="Nos",
             reorder="20", category="Modules"):
    r = client.post("/stock/items/new", data={"code": code, "name": name, "category": category,
                                              "unit": unit, "hsn": "8541", "reorder_level": reorder,
                                              "active": "1"})
    assert r.status_code == 302, r.get_data(as_text=True)[:2000]
    return next(i["id"] for i in STORE["stock_items"].values() if i["code"] == code)


def post(client, kind, **f):
    url = {"inward": "/stock/inward", "issue": "/stock/issue", "return": "/stock/return",
           "consume": "/stock/consume"}[kind]
    f.setdefault("date", TODAY)
    return client.post(url, data=f)


def last_move():
    return max(STORE["stock_moves"].values(), key=lambda m: m["seq"])


def store_qty(item_id):
    return stock.store_qty(stock.replay().balances, item_id)


def site_qty(item_id, pid):
    return (stock.replay().balances.get((item_id, SC.proj_loc(pid))) or {}).get("qty", 0.0)


@pytest.fixture()
def stocked(client):
    """One item with 100 received at 10 and 50 at 16 (average 12)."""
    iid = new_item(client)
    assert post(client, "inward", item_id=iid, qty="100", rate="10", supplier="SunPeak",
                ref_doc="INV-1", date=YESTERDAY).status_code == 302
    assert post(client, "inward", item_id=iid, qty="50", rate="16", supplier="SunPeak",
                ref_doc="INV-2").status_code == 302
    return iid


# ── the material master ─────────────────────────────────────────────────────
def test_a_material_is_created_with_who_and_when(client):
    iid = new_item(client)
    it = STORE["stock_items"][iid]
    assert it["unit"] == "Nos" and it["reorder_level"] == 20
    assert it["created_by"] and it["created_at"]


def test_item_codes_are_unique(client):
    new_item(client)
    r = client.post("/stock/items/new", data={"code": "mod-545", "name": "x", "category": "Modules",
                                              "unit": "Nos", "reorder_level": "0"})
    assert r.status_code == 200 and "already used" in r.get_data(as_text=True)


def test_a_material_can_be_started_from_a_spec_variant_and_the_text_is_copied(client):
    sid, spec = next(iter(STORE["specs"].items()))
    html = client.get(f"/stock/items/new?spec={sid}|0").get_data(as_text=True)
    assert spec["variants"][0]["unit"] in html
    r = client.post("/stock/items/new", data={"code": "FROM-SPEC", "name": spec["title"],
                                              "category": "Other", "unit": spec["variants"][0]["unit"],
                                              "reorder_level": "0", "spec_key": f"{sid}|0"})
    assert r.status_code == 302
    it = next(i for i in STORE["stock_items"].values() if i["code"] == "FROM-SPEC")
    assert it["spec_id"] == sid and it["spec_code"] == spec["code"]
    # Copied, not referenced: deleting the spec leaves the material whole.
    del STORE["specs"][sid]
    assert client.get("/stock/items").status_code == 200


def test_the_unit_is_locked_once_a_movement_exists(client, stocked):
    r = client.post(f"/stock/items/edit/{stocked}", data={"code": "MOD-545", "name": "n", "category": "Modules",
                                                         "unit": "Box", "reorder_level": "20"})
    assert "cannot change" in r.get_data(as_text=True)
    assert STORE["stock_items"][stocked]["unit"] == "Nos"


def test_the_reorder_level_is_editable(client, stocked):
    client.post(f"/stock/items/edit/{stocked}", data={"code": "MOD-545", "name": "n", "category": "Modules",
                                                     "unit": "Nos", "reorder_level": "500"})
    assert STORE["stock_items"][stocked]["reorder_level"] == 500


# ── movements and balances ──────────────────────────────────────────────────
def test_receive_issue_consume_return_and_the_balances(client, stocked):
    pid = _project()
    assert post(client, "issue", item_id=stocked, project_id=pid, qty="60").status_code == 302
    assert post(client, "consume", item_id=stocked, project_id=pid, qty="25",
                remarks="Shed 1 row A").status_code == 302
    assert post(client, "return", item_id=stocked, project_id=pid, qty="5").status_code == 302
    assert store_qty(stocked) == 95           # 150 - 60 + 5
    assert site_qty(stocked, pid) == 30       # 60 - 25 - 5
    m = [x for x in STORE["stock_moves"].values() if x["kind"] == "consume"][0]
    assert m["remarks"] == "Shed 1 row A"
    assert m["created_by_name"] == "Test Owner" and m["created_at"]


def test_the_overview_shows_weighted_average_cost_and_value(client, stocked):
    html = client.get("/stock/").get_data(as_text=True)
    assert "&#8377;&nbsp;12</td>" in html             # average cost
    assert "&#8377;&nbsp;1,800</td>" in html          # 150 x 12


def test_an_issue_beyond_store_stock_is_refused_and_nothing_is_written(client, stocked):
    n = len(STORE["stock_moves"])
    r = post(client, "issue", item_id=stocked, project_id=_project(), qty="151")
    assert r.status_code == 200 and "Not enough stock" in r.get_data(as_text=True)
    assert len(STORE["stock_moves"]) == n


def test_consumption_beyond_what_reached_the_site_is_refused(client, stocked):
    post(client, "issue", item_id=stocked, project_id=_project(), qty="10")
    r = post(client, "consume", item_id=stocked, project_id=_project(), qty="11")
    assert "Not enough stock" in r.get_data(as_text=True)


@pytest.mark.parametrize("over,why", [
    ({"qty": "0"}, "greater than zero"), ({"qty": "-3"}, "greater than zero"),
    ({"qty": "abc"}, "greater than zero"), ({"date": TOMORROW}, "future"),
    ({"date": "2026-13-40"}, "valid date"), ({"supplier": ""}, "supplier"),
    ({"rate": "-1"}, "Rate"), ({"item_id": "nope"}, "Choose a material"),
])
def test_inward_validation(client, over, why):
    iid = new_item(client)
    f = dict(item_id=iid, qty="5", rate="10", supplier="S")
    f.update(over)
    r = post(client, "inward", **f)
    assert r.status_code == 200 and why in r.get_data(as_text=True)
    assert not STORE["stock_moves"]


def test_issue_needs_a_project(client, stocked):
    r = post(client, "issue", item_id=stocked, project_id="", qty="1")
    assert "Choose a project" in r.get_data(as_text=True)


def test_an_inactive_material_cannot_be_moved(client, stocked):
    STORE["stock_items"][stocked]["active"] = False
    r = post(client, "inward", item_id=stocked, qty="1", rate="1", supplier="S")
    assert "Choose a material" in r.get_data(as_text=True)


def test_movement_numbers_run_in_sequence(client, stocked):
    nos = sorted(m["no"] for m in STORE["stock_moves"].values())
    assert nos == ["MV-00001", "MV-00002"]


# ── reversing entries ───────────────────────────────────────────────────────
def test_a_reversal_cancels_the_entry_and_leaves_the_original_untouched(client, stocked):
    original = last_move()
    snapshot = json.dumps(original, sort_keys=True)
    r = client.post(f"/stock/reverse/{original['id']}", data={"date": TODAY, "reason": "Wrong rate"})
    assert r.status_code == 302
    rev = last_move()
    assert rev["kind"] == "reversal" and rev["reverses"] == original["id"]
    assert rev["reason"] == "Wrong rate" and rev["created_by_name"] == "Test Owner"
    assert json.dumps(STORE["stock_moves"][original["id"]], sort_keys=True) == snapshot
    assert store_qty(stocked) == 100
    bal = stock.replay().balances[(stocked, SC.STORE_LOC)]
    assert SC.avg_cost(bal) == pytest.approx(10.0)


def test_an_entry_cannot_be_reversed_twice_and_a_reversal_cannot_be_reversed(client, stocked):
    original = last_move()
    client.post(f"/stock/reverse/{original['id']}", data={"date": TODAY, "reason": "x"})
    n = len(STORE["stock_moves"])
    client.post(f"/stock/reverse/{original['id']}", data={"date": TODAY, "reason": "x"})
    client.post(f"/stock/reverse/{last_move()['id']}", data={"date": TODAY, "reason": "x"})
    assert len(STORE["stock_moves"]) == n


def test_a_reversal_needs_a_reason_and_a_date_not_before_the_original(client, stocked):
    first = min(STORE["stock_moves"].values(), key=lambda m: m["seq"])
    r = client.post(f"/stock/reverse/{first['id']}", data={"date": TODAY, "reason": ""})
    assert "reason" in r.get_data(as_text=True)
    early = (datetime.date.fromisoformat(first["date"]) - datetime.timedelta(days=1)).isoformat()
    r = client.post(f"/stock/reverse/{first['id']}", data={"date": early, "reason": "x"})
    assert "before the entry" in r.get_data(as_text=True)


def test_reversing_a_receipt_that_was_already_issued_is_refused(client, stocked):
    post(client, "issue", item_id=stocked, project_id=_project(), qty="140")
    first = min(STORE["stock_moves"].values(), key=lambda m: m["seq"])
    r = client.post(f"/stock/reverse/{first['id']}", data={"date": TODAY, "reason": "x"})
    assert "Not enough stock" in r.get_data(as_text=True)


def test_there_is_no_edit_or_delete_route_for_a_movement():
    import app as A
    rules = [r.rule for r in A.app.url_map.iter_rules() if r.endpoint.startswith("stock.")]
    assert not any(re.search(r"(edit|delete|remove)", r) and "/move" in r for r in rules)
    assert not any("move" in r and "delete" in r for r in rules)


def test_the_register_marks_reversed_entries(client, stocked):
    original = last_move()
    client.post(f"/stock/reverse/{original['id']}", data={"date": TODAY, "reason": "x"})
    html = client.get("/stock/moves").get_data(as_text=True)
    assert f"Reversed by {last_move()['no']}" in html and f"Reversal of {original['no']}" in html


# ── reorder alerts and the dashboard ────────────────────────────────────────
def test_low_stock_lists_items_at_or_below_their_level(client):
    a = new_item(client, "A1", "Item A", reorder="10")
    b = new_item(client, "B1", "Item B", reorder="10")
    c = new_item(client, "C1", "Item C", reorder="0")
    post(client, "inward", item_id=a, qty="10", rate="1", supplier="S")   # at level
    post(client, "inward", item_id=b, qty="11", rate="1", supplier="S")   # above
    low = [it["code"] for it, _q in stock.low_stock()]
    assert low == ["A1"]                       # C has no level: not tracked
    html = client.get("/stock/reports/low-stock").get_data(as_text=True)
    assert "Item A" in html and "Item B" not in html and "Item C" not in html


def test_an_issue_that_crosses_the_level_raises_the_alert(client, stocked):
    assert not stock.low_stock()
    post(client, "issue", item_id=stocked, project_id=_project(), qty="130")   # 20 left = level
    assert [it["code"] for it, _q in stock.low_stock()] == ["MOD-545"]


def test_the_dashboard_panel_shows_low_stock_and_todays_consumption(client, stocked):
    pid = _project()
    post(client, "issue", item_id=stocked, project_id=pid, qty="135")
    post(client, "consume", item_id=stocked, project_id=pid, qty="7")
    html = client.get("/").get_data(as_text=True)
    assert "At or below reorder level: 1" in html
    assert "Consumed today: " in html and "1 entry logged today" in html
    assert "1 item at or below reorder level" in html          # the zone card caption


def test_the_dashboard_panel_is_absent_before_any_material_exists(client):
    assert "At or below reorder level" not in client.get("/").get_data(as_text=True)


def test_days_of_cover_follows_the_issue_rate(client, stocked):
    post(client, "issue", item_id=stocked, project_id=_project(), qty="30")
    rate = stock.issue_rate(stocked)
    assert rate == pytest.approx(30 / stock.COVER_WINDOW_DAYS)
    assert stock.days_cover(120, rate) == pytest.approx(120)


# ── BOQ planned vs issued vs consumed ───────────────────────────────────────
def _map_first_supply_line(client, iid):
    bid = demo_boq_id()
    unit = STORE["stock_items"][iid]["unit"]
    line = next(li for li in STORE["boqs"][bid]["line_items"]
                if not li.get("is_header") and float(li.get("total_qty") or 0)
                and float(li.get("supply_rate") or 0) and stock.same_unit(li.get("unit"), unit))
    r = client.post(f"/stock/boq/{bid}/map", data={f"map_{line['line_id']}": iid})
    assert r.status_code == 302
    return bid, line


def test_unmapped_boq_lines_are_never_guessed(client, stocked):
    pv = stock.planned_vs_actual(_project())
    assert pv["rows"] == [] and pv["unmapped"]


def test_planned_vs_issued_vs_consumed_and_overuse(client, stocked):
    pid = _project()
    bid, line = _map_first_supply_line(client, stocked)
    planned = float(line["total_qty"])
    pv = {r["item"]["id"]: r for r in stock.planned_vs_actual(pid)["rows"]}
    assert pv[stocked]["planned"] == planned and pv[stocked]["status"] == "within"
    # Issue above plan (top the store up first if the BOQ quantity is large).
    need = planned + 5
    post(client, "inward", item_id=stocked, qty=str(need), rate="12", supplier="S")
    post(client, "issue", item_id=stocked, project_id=pid, qty=str(need))
    row = {r["item"]["id"]: r for r in stock.planned_vs_actual(pid)["rows"]}[stocked]
    assert row["issued"] == pytest.approx(need) and row["status"] == "over_issued"
    post(client, "consume", item_id=stocked, project_id=pid, qty=str(planned + 1))
    row = {r["item"]["id"]: r for r in stock.planned_vs_actual(pid)["rows"]}[stocked]
    assert row["consumed"] == pytest.approx(planned + 1) and row["status"] == "over_used"
    html = client.get(f"/stock/project/{pid}").get_data(as_text=True)
    assert "Used above plan" in html


def test_returns_and_reversals_reduce_issued(client, stocked):
    pid = _project()
    _map_first_supply_line(client, stocked)
    post(client, "issue", item_id=stocked, project_id=pid, qty="10")
    post(client, "return", item_id=stocked, project_id=pid, qty="3")
    post(client, "issue", item_id=stocked, project_id=pid, qty="4")
    client.post(f"/stock/reverse/{last_move()['id']}", data={"date": TODAY, "reason": "x"})
    row = {r["item"]["id"]: r for r in stock.planned_vs_actual(pid)["rows"]}[stocked]
    assert row["issued"] == pytest.approx(7)


def test_a_revision_inherits_the_mapping_of_the_revision_it_supersedes(client, stocked):
    import copy
    bid, line = _map_first_supply_line(client, stocked)
    rev = copy.deepcopy(STORE["boqs"][bid])
    rev.update(id="rev-1", supersedes=bid, rev_no=1)
    STORE["boqs"]["rev-1"] = rev
    assert stock.mapping_for("rev-1")[line["line_id"]] == stocked
    assert [b["id"] for b in stock.current_boqs(_project())] == ["rev-1"]


def test_material_issued_to_a_project_with_no_mapping_shows_as_not_in_boq(client, stocked):
    post(client, "issue", item_id=stocked, project_id=_project(), qty="2")
    row = stock.planned_vs_actual(_project())["rows"][0]
    assert row["planned"] is None and row["status"] == "not_in_boq"


def test_the_mapping_refuses_an_unknown_item_id(client, stocked):
    bid = demo_boq_id()
    line = next(li for li in STORE["boqs"][bid]["line_items"] if not li.get("is_header"))
    client.post(f"/stock/boq/{bid}/map", data={f"map_{line['line_id']}": "forged"})
    assert stock.mapping_for(bid) == {}


def test_the_mapping_refuses_a_line_counted_in_another_unit(client, stocked):
    bid = demo_boq_id()
    line = next(li for li in STORE["boqs"][bid]["line_items"]
                if not li.get("is_header") and li.get("unit")
                and not stock.same_unit(li.get("unit"), "Nos"))
    r = client.post(f"/stock/boq/{bid}/map", data={f"map_{line['line_id']}": stocked})
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Not saved" in html and "different unit" in html
    assert stock.mapping_for(bid) == {}


@pytest.mark.parametrize("a,b,same", [("Nos", "nos.", True), ("Mtr", "MTR", True),
                                      ("kWp", "kg", False), ("", "", False), ("Set", "Nos", False)])
def test_same_unit_ignores_case_and_full_stops_only(a, b, same):
    assert stock.same_unit(a, b) is same


def test_the_mapping_never_writes_the_boq(client, stocked):
    bid = demo_boq_id()
    before = json.dumps(STORE["boqs"][bid], sort_keys=True)
    _map_first_supply_line(client, stocked)
    assert json.dumps(STORE["boqs"][bid], sort_keys=True) == before


# ── reports and Excel ───────────────────────────────────────────────────────
def _xlsx_rows(resp, sheet=1):
    assert resp.mimetype == xlsxwrite.MIME
    z = zipfile.ZipFile(io.BytesIO(resp.data))
    xml = z.read(f"xl/worksheets/sheet{sheet}.xml").decode()
    return re.findall(r"<row [^>]*>(.*?)</row>", xml)


def test_every_report_exports_to_excel(client, stocked):
    pid = _project()
    post(client, "issue", item_id=stocked, project_id=pid, qty="5")
    post(client, "consume", item_id=stocked, project_id=pid, qty="2")
    for url in (f"/stock/reports/ledger?item={stocked}&export=xlsx",
                "/stock/reports/consumption?export=xlsx", "/stock/reports/low-stock?export=xlsx",
                "/stock/moves?export=xlsx"):
        r = client.get(url)
        assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"], url
        assert len(_xlsx_rows(r)) >= 1


def test_the_ledger_shows_every_movement_with_a_running_balance(client, stocked):
    post(client, "issue", item_id=stocked, project_id=_project(), qty="5")
    rows = _xlsx_rows(client.get(f"/stock/reports/ledger?item={stocked}&loc=store&export=xlsx"))
    assert len(rows) == 1 + 1 + 3            # header, opening, two receipts and one issue
    assert ">145<" in rows[-1]


def test_the_ledger_opening_balance_honours_the_date_range(client, stocked):
    html = client.get(f"/stock/reports/ledger?item={stocked}&loc=store&date_from={TODAY}").get_data(as_text=True)
    assert "Opening balance 100 Nos" in html


def test_consumption_by_project_is_net_of_reversals(client, stocked):
    pid = _project()
    post(client, "issue", item_id=stocked, project_id=pid, qty="20")
    post(client, "consume", item_id=stocked, project_id=pid, qty="6")
    post(client, "consume", item_id=stocked, project_id=pid, qty="4")
    client.post(f"/stock/reverse/{last_move()['id']}", data={"date": TODAY, "reason": "x"})
    rows = stock.consumption_rows(pid)
    assert len(rows) == 1 and rows[0][2] == pytest.approx(6) and rows[0][3] == pytest.approx(72)


def test_the_written_workbook_opens_in_a_real_reader():
    openpyxl = pytest.importorskip("openpyxl")
    data = xlsxwrite.workbook([("A/B:C", [["Head", "x"], ["a & <b>", 3.5], [None, 2]])])
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb.active
    assert ws.title == "A-B-C"
    assert [c.value for c in ws[2]] == ["a & <b>", 3.5] and ws["B3"].value == 2


# ── Excel inward upload ─────────────────────────────────────────────────────
def test_the_template_downloads_with_the_expected_columns(client, stocked):
    rows = _xlsx_rows(client.get("/stock/inward/template"))
    for col in stock.UPLOAD_COLUMNS:
        assert col in rows[0]


def _upload(client, rows):
    data = xlsxwrite.workbook([("Inward", [stock.UPLOAD_COLUMNS] + rows)])
    return client.post("/stock/inward/upload",
                       data={"file": (io.BytesIO(data), "inward.xlsx")},
                       content_type="multipart/form-data")


def test_an_upload_previews_then_saves_only_on_confirm(client, stocked):
    pytest.importorskip("openpyxl")
    n = len(STORE["stock_moves"])
    r = _upload(client, [["MOD-545", 12, 11.5, "BrightVolt", TODAY, "BV-9", ""],
                         ["mod-545", 3, 0, "BrightVolt", TODAY, "", "free sample"]])
    html = r.get_data(as_text=True)
    assert "Confirm and save 2 receipts" in html and len(STORE["stock_moves"]) == n
    payload = re.search(r'name="confirm_rows" value="([^"]*)"', html).group(1)
    import html as H
    r = client.post("/stock/inward/upload", data={"confirm_rows": H.unescape(payload)})
    assert r.status_code == 302
    new = sorted((m for m in STORE["stock_moves"].values() if m["source"] == "excel"), key=lambda m: m["seq"])
    assert [m["qty"] for m in new] == [12, 3] and new[0]["supplier"] == "BrightVolt"
    assert store_qty(stocked) == 165


def test_an_upload_with_one_bad_row_saves_nothing(client, stocked):
    pytest.importorskip("openpyxl")
    n = len(STORE["stock_moves"])
    r = _upload(client, [["MOD-545", 12, 11.5, "S", TODAY, "", ""],
                         ["NOPE", 1, 1, "S", TODAY, "", ""],
                         ["MOD-545", -1, 1, "S", TODAY, "", ""]])
    html = r.get_data(as_text=True)
    assert "Nothing was saved" in html and "Unknown item code" in html and "Row 4" in html
    assert len(STORE["stock_moves"]) == n


def test_a_tampered_confirmation_is_checked_again(client, stocked):
    rows = [{"row": 2, "item_code": "MOD-545", "qty_raw": "-5", "rate_raw": "1", "supplier": "S",
             "date": TODAY, "ref_doc": "", "remarks": ""}]
    n = len(STORE["stock_moves"])
    r = client.post("/stock/inward/upload", data={"confirm_rows": json.dumps(rows)})
    assert "Nothing was saved" in r.get_data(as_text=True) and len(STORE["stock_moves"]) == n


def test_parse_upload_rows_needs_the_header():
    rows, problems = stock.parse_upload_rows([[1, ["Code", "Qty"]], [2, ["X", 1]]])
    assert rows == [] and "header" in problems[0]


# ── permissions ─────────────────────────────────────────────────────────────
ALLOWED = {
    # role:            (view, inward, issue, consume, reverse, manage)
    "owner":            (1, 1, 1, 1, 1, 1),
    "director":         (1, 1, 1, 1, 1, 1),
    "operation-head":   (1, 1, 1, 1, 1, 1),
    "purchase-manager": (1, 1, 1, 0, 0, 1),
    "accountant":       (1, 0, 0, 0, 0, 0),
    "hr":               (0, 0, 0, 0, 0, 0),
    "sales-manager":    (0, 0, 0, 0, 0, 0),
}


@pytest.mark.parametrize("slug", list(ALLOWED))
def test_each_role_reaches_exactly_its_stock_pages(client, slug):
    iid = new_item(client)
    post(client, "inward", item_id=iid, qty="10", rate="1", supplier="S")
    mid = last_move()["id"]
    _as(client, slug)
    view, inward, issue, consume, reverse, manage = ALLOWED[slug]
    checks = [(view, "/stock/"), (view, "/stock/moves"), (view, "/stock/reports/low-stock"),
              (view, f"/stock/reports/ledger?item={iid}"), (view, "/stock/reports/consumption"),
              (view, f"/stock/project/{_project()}"),
              (inward, "/stock/inward"), (inward, "/stock/inward/upload"), (inward, "/stock/inward/template"),
              (issue, "/stock/issue"), (issue, "/stock/return"), (consume, "/stock/consume"),
              (reverse, f"/stock/reverse/{mid}"), (manage, "/stock/items/new"),
              (manage, f"/stock/boq/{demo_boq_id()}/map")]
    for ok, url in checks:
        code = client.get(url).status_code
        assert (code == 200) == bool(ok), f"{slug} GET {url} answered {code}"


@pytest.mark.parametrize("slug", ["accountant", "hr", "sales-manager", "purchase-manager"])
def test_a_refused_role_cannot_post_consumption_by_url(client, slug):
    iid = new_item(client)
    post(client, "inward", item_id=iid, qty="10", rate="1", supplier="S")
    post(client, "issue", item_id=iid, project_id=_project(), qty="5")
    n = len(STORE["stock_moves"])
    _as(client, slug)
    r = post(client, "consume", item_id=iid, project_id=_project(), qty="1")
    assert r.status_code in (302, 403) and len(STORE["stock_moves"]) == n


def test_buttons_follow_the_role(client, stocked):
    _as(client, "accountant")
    html = client.get("/stock/").get_data(as_text=True)
    assert "Receive material" not in html and "Log consumption" not in html
    _as(client, "purchase-manager")
    html = client.get("/stock/").get_data(as_text=True)
    assert "Receive material" in html and "Log consumption" not in html


def test_every_stock_permission_is_in_the_stores_group():
    perms = [p for p in auth.PERMISSIONS if p.startswith("stock.")]
    assert len(perms) == 6 and all(auth.PERMISSIONS[p][1] == "Stores" for p in perms)


# ── escaping and wording ────────────────────────────────────────────────────
PAYLOAD = '<script>alert(1)</script>"\''


def test_user_text_is_escaped_on_every_stock_page(client):
    iid = new_item(client, code="ESC-1", name="Item " + PAYLOAD)
    post(client, "inward", item_id=iid, qty="5", rate="1", supplier="Sup " + PAYLOAD,
         ref_doc="R" + PAYLOAD[:20], remarks="Rem " + PAYLOAD)
    post(client, "issue", item_id=iid, project_id=_project(), qty="5", remarks=PAYLOAD)
    mid = last_move()["id"]
    for url in ("/stock/", "/stock/items", "/stock/moves", f"/stock/move/{mid}",
                f"/stock/reports/ledger?item={iid}", "/stock/reports/consumption",
                f"/stock/project/{_project()}", "/stock/inward", f"/stock/boq/{demo_boq_id()}/map",
                "/stock/moves?kind=" + PAYLOAD, "/stock/?msg=" + PAYLOAD):
        html = client.get(url).get_data(as_text=True)
        assert "<script>alert(1)" not in html, url


STOCK_PAGES = ("/stock/", "/stock/items", "/stock/items/new", "/stock/inward", "/stock/issue",
               "/stock/return", "/stock/consume", "/stock/inward/upload", "/stock/moves",
               "/stock/reports/ledger", "/stock/reports/consumption", "/stock/reports/low-stock")


def _visible(html):
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    main = html.split("<main", 1)[-1]          # the shared shell is not this module's
    return re.sub(r"<[^>]+>", " ", main)


def test_no_em_dash_in_any_stock_page(client, stocked):
    pid = _project()
    post(client, "issue", item_id=stocked, project_id=pid, qty="5")
    mid = last_move()["id"]
    urls = STOCK_PAGES + (f"/stock/move/{mid}", f"/stock/reverse/{mid}", f"/stock/project/{pid}",
                          f"/stock/reports/ledger?item={stocked}", f"/stock/boq/{demo_boq_id()}/map")
    for url in urls:
        text = _visible(client.get(url).get_data(as_text=True))
        # The demo world's own project name is data, not this module's wording.
        for name in [p.get("name", "") for p in STORE["projects"].values()] + \
                    [b.get("project_name", "") for b in STORE["boqs"].values()] + \
                    [li.get("description", "") for b in STORE["boqs"].values() for li in b["line_items"]]:
            text = text.replace(name, "")
        assert "—" not in text and "&mdash;" not in text, url


def test_the_stock_module_source_writes_no_em_dash_into_html():
    import pathlib
    src = pathlib.Path(stock.__file__).read_text(encoding="utf-8")
    body = src.split('stock_bp = Blueprint', 1)[1]
    code = re.sub(r'(?s)"""(.*?)"""', lambda m: m.group(0) if "<" in m.group(1) else '""', body)
    code = "\n".join(l for l in code.splitlines() if not l.strip().startswith("#"))
    assert "&mdash;" not in code and "—" not in code
