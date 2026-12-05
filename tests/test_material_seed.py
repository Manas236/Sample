"""
DEMO BRANCH: the Stores demo data (`material_seed.py`) and its place in
`tools/seed_demo.py`.

Built in memory through the routes on top of the solar demo, exactly as the
tool builds it into MySQL. These hold what the demo script shows (four items
low, consumption today, planned vs issued on every project, one reversal),
that the seed is idempotent, and that it refuses a half-built state.
"""

import datetime as dt

import pytest

import auth
import db
import material_seed as MS
import solar_seed as SS
import stock
from store import STORE


@pytest.fixture()
def seeded(client):
    for c in db.COLLECTIONS:
        if c not in ("users", "roles"):
            STORE[c].clear()
    SS.build(client, STORE)
    made = SS.create_users(auth)
    assert MS.state(STORE) == "absent" and MS.permission_problems(auth) == []
    yield MS.build(client, STORE, auth)
    _drop_users(made)


def _drop_users(usernames):
    """Users outlive a test in this suite (conftest keeps them), and later
    files use these same usernames for their own cases."""
    for name in usernames:
        u = auth.find_user(name)
        if u:
            auth.users().pop(u["id"], None)


def test_the_plan_never_takes_any_location_below_zero_and_ends_with_the_four_low_items():
    # The arithmetic alone, before any route: replay the plan by hand.
    bal = {}
    for m in MS.plan():
        q = m["qty"]
        store_k, site_k = (m["code"], "store"), (m["code"], m.get("proj"))
        if m["kind"] == "inward":
            bal[store_k] = bal.get(store_k, 0) + q
        elif m["kind"] == "issue":
            bal[store_k] = bal.get(store_k, 0) - q
            bal[site_k] = bal.get(site_k, 0) + q
        elif m["kind"] == "return":
            bal[site_k] = bal.get(site_k, 0) - q
            bal[store_k] = bal.get(store_k, 0) + q
        else:
            bal[site_k] = bal.get(site_k, 0) - q
        assert min(bal.values()) >= 0, m
    level = {c: lvl for c, _n, _k, _u, _h, lvl in MS.ITEMS}
    low = {c for c in MS.CODES if level[c] > 0 and bal.get((c, "store"), 0) <= level[c]}
    assert low == MS.LOW_AT_END


def test_the_seed_writes_items_projects_mappings_and_history(seeded):
    assert MS.state(STORE) == "complete"
    assert {i["code"] for i in STORE["stock_items"].values()} == set(MS.CODES)
    names = {p["name"] for p in STORE["projects"].values()}
    assert {MS.PROJECT_3["name"], MS.PROJECT_4["name"]} <= names and len(names) == 4
    # Every project's current BOQ carries its hand mapping, all four of them.
    for key, by_line in MS.MAPPINGS.items():
        assert sum(1 for v in stock.mapping_for(seeded["boqs"][key]).values() if v) == len(by_line)
    # About sixty days, ending today.
    dates = sorted(m["date"] for m in STORE["stock_moves"].values())
    today = dt.date.today()
    assert dates[0] == (today - dt.timedelta(days=59)).isoformat()
    assert dates[-1] >= (today - dt.timedelta(days=1)).isoformat()
    assert seeded["moves"] > 300


def test_exactly_the_four_planned_items_are_low(seeded):
    assert {it["code"] for it, _q in stock.low_stock()} == MS.LOW_AT_END


def test_the_wrong_issue_is_reversed_with_its_reason_and_nets_to_nothing(seeded):
    revs = [m for m in STORE["stock_moves"].values() if m["kind"] == "reversal"]
    assert len(revs) == 1
    orig = STORE["stock_moves"][revs[0]["reverses"]]
    assert orig["qty"] == 4000 and "Wrong quantity" in revs[0]["reason"]
    p2 = {r["item"]["code"]: r for r in stock.planned_vs_actual(seeded["projects"]["P2"])["rows"]}
    assert p2["DC-4SQ"]["issued"] == pytest.approx(900)        # 500 + 400, not 4900


def test_the_right_people_posted_each_kind(seeded):
    by = {}
    for m in STORE["stock_moves"].values():
        by.setdefault(m["kind"], set()).add(m["created_by_name"])
    assert by["inward"] == {"Sameer Kulkarni"} and by["issue"] == {"Sameer Kulkarni"}
    assert by["consume"] == {"Rohit Patil"} and by["reversal"] == {"Rohit Patil"}


def test_planned_vs_issued_shows_every_status_somewhere(seeded):
    statuses = set()
    for key in MS.MAPPINGS:
        statuses |= {r["status"] for r in stock.planned_vs_actual(seeded["projects"][key])["rows"]}
    assert {"within", "over_issued", "not_in_boq"} <= statuses
    # Project 1's structure is priced per kWp: left unmapped, and listed as such.
    p1 = stock.planned_vs_actual(seeded["projects"]["P1"])
    assert any(li.get("unit") == "kWp" for _b, li in p1["unmapped"])


def test_today_has_consumption_on_the_day_of_the_seed(seeded):
    used = stock.consumed_on(dt.date.today().isoformat())
    assert used, "the dashboard's used-today list would be empty on the day of the seed"


def test_the_pages_render_on_the_seeded_data(seeded, client):
    for url in ("/", "/stock/", "/stock/items", "/stock/moves", "/stock/reports/ledger",
                "/stock/reports/consumption", "/stock/reports/low-stock"):
        r = client.get(url)
        assert r.status_code == 200, url
    for pid in seeded["projects"].values():
        assert client.get(f"/stock/project/{pid}").status_code == 200
    html = client.get("/").get_data(as_text=True)
    assert "At or below reorder level" in html and "MC4 connector pair" in html


def test_a_second_run_is_seen_as_complete(seeded):
    assert MS.state(STORE) == "complete"


def test_a_half_built_seed_is_partial_and_not_absent(seeded):
    STORE["stock_moves"].clear()
    assert MS.state(STORE) == "partial"


def test_new_names_carry_no_em_dash():
    text = repr((MS.ITEMS, MS.ADDRESSES, MS.PROJECT_3, MS.PROJECT_4, MS.BOQ3_LINES,
                 MS.BOQ4_LINES, MS.RETURNS, MS.WRONG_ISSUE, MS.AREAS, MS.ACTIVITY))
    assert "—" not in text and "–" not in text


def test_the_permission_check_names_what_is_missing(seeded):
    ops = auth.find_user("operations")
    role = auth.roles()[ops["role_ids"][0]]
    saved = list(role["permissions"])
    role["permissions"] = [p for p in saved if p != "stock.consume"]
    try:
        assert MS.permission_problems(auth) == ["operations lacks stock.consume"]
    finally:
        role["permissions"] = saved


# ── tools/seed_demo.py: the top-up, the no-op and the refusals ─────────────
def _tool():
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parent.parent / "tools" / "seed_demo.py"
    spec = importlib.util.spec_from_file_location("seed_demo_tool_ms", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def demo_box(monkeypatch, client):
    """The tool's guards satisfied, and a database holding the solar demo only."""
    monkeypatch.setenv("QMS_DEMO_DATA", "true")
    monkeypatch.setitem(db.CONFIG, "name", SS.DEMO_DB_NAME)
    monkeypatch.setattr(db, "is_live", lambda: True)
    monkeypatch.setattr(db, "sync", lambda _s: None)
    for c in db.COLLECTIONS:
        if c not in ("users", "roles"):
            STORE[c].clear()
    made = SS.create_users(auth)
    SS.build(client, STORE)
    yield _tool()
    _drop_users(made)


def test_the_tool_tops_up_a_solar_demo_with_no_materials_and_then_does_nothing(demo_box, capsys):
    assert MS.state(STORE) == "absent"
    assert demo_box.main([]) == 0
    assert "Top-up" in capsys.readouterr().out and MS.state(STORE) == "complete"
    n = len(STORE["stock_moves"])
    assert demo_box.main([]) == 0
    assert "Already seeded" in capsys.readouterr().out
    assert len(STORE["stock_moves"]) == n, "a second run must add nothing"


def test_the_tool_check_reports_a_top_up_and_writes_nothing(demo_box, capsys):
    assert demo_box.main(["--check"]) == 0
    assert "a top-up may run" in capsys.readouterr().out and MS.state(STORE) == "absent"


def test_the_tool_refuses_a_partial_material_seed(demo_box, capsys, client):
    client.post("/stock/items/new", data={"code": MS.CODES[0], "name": "x", "category": "Modules",
                                          "unit": "Nos", "reorder_level": "0"})
    assert MS.state(STORE) == "partial"
    assert demo_box.main([]) == 3
    assert "only partly there" in capsys.readouterr().out
    assert len(STORE["stock_items"]) == 1


def test_the_tool_refuses_until_the_stock_permissions_are_granted(demo_box, capsys):
    role = auth.roles()[auth.find_user("purchase")["role_ids"][0]]
    saved = list(role["permissions"])
    role["permissions"] = [p for p in saved if not p.startswith("stock.")]
    try:
        assert demo_box.main([]) == 2
        out = capsys.readouterr().out
        assert "reconcile_role_permissions.py --only stock. --write" in out
        assert MS.state(STORE) == "absent"
    finally:
        role["permissions"] = saved
