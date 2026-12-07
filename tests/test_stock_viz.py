"""
DEMO BRANCH: the Stores charts (`stockviz.py`, 7 December 2026).

Every Stores page that draws charts is fetched on the full demo seed and on an
empty store, so a chart can never take a page down; the charts are real SVG
with a hover figure on each mark; and the leaf's helpers give the figures the
axes print.
"""
import os

import pytest

import auth
import db
import material_seed as MS
import solar_seed as SS
import stockviz as V
from store import STORE
from tests.test_material_seed import _drop_users


@pytest.fixture()
def seeded(client):
    for c in db.COLLECTIONS:
        if c not in ("users", "roles"):
            STORE[c].clear()
    SS.build(client, STORE)
    made = SS.create_users(auth)
    MS.build(client, STORE, auth)
    yield client
    _drop_users(made)


def _get(client, url):
    r = client.get(url)
    assert r.status_code == 200, (url, r.status_code)
    return r.get_data(as_text=True)


def _dump(name, page):
    out = os.environ.get("STOCKVIZ_DUMP")
    if out:
        with open(os.path.join(out, name + ".html"), "w") as f:
            f.write(page)


def test_every_stores_page_draws_its_charts_on_the_demo_seed(seeded):
    items = STORE["stock_items"]
    busy = {}
    for m in STORE["stock_moves"].values():
        busy[m["item_id"]] = busy.get(m["item_id"], 0) + 1
    item_id = max((i["id"] for i in items.values() if float(i.get("reorder_level") or 0)),
                  key=lambda iid: busy.get(iid, 0))
    pid = next(iter(STORE["projects"]))
    pages = {
        "overview": "/stock/",
        "moves": "/stock/moves",
        "ledger_store": f"/stock/reports/ledger?item={item_id}&loc=store",
        "ledger_all": f"/stock/reports/ledger?item={item_id}",
        "project": f"/stock/project/{pid}",
    }
    for name, url in pages.items():
        page = _get(seeded, url)
        _dump(name, page)
        assert 'class="viz-card' in page, name
        assert "<svg" in page and "<title>" in page, name
        assert 'class="viz-empty"' not in page, name
    assert "Days of cover left" in _get(seeded, "/stock/")
    assert "Daily activity" in _get(seeded, "/stock/moves")
    assert "reorder level" in _get(seeded, pages["ledger_store"])


def test_a_filter_that_matches_nothing_draws_no_chart_and_still_loads(seeded):
    page = _get(seeded, "/stock/moves?date_from=1999-01-01&date_to=1999-01-02")
    assert "Daily activity" not in page


def test_an_empty_store_draws_no_charts(client):
    for c in db.COLLECTIONS:
        if c not in ("users", "roles"):
            STORE[c].clear()
    page = _get(client, "/stock/")
    assert 'class="viz-card' not in page
    _get(client, "/stock/moves")


def test_labels_are_escaped_and_figures_are_compact():
    svg = V.hbars([{"label": "<b>x</b>", "value": 3, "text": "3", "tip": "a&b"}])
    assert "<b>x</b>" not in svg and "&lt;b&gt;x&lt;/b&gt;" in svg and "a&amp;b" in svg
    assert V.compact_inr(1250) == "₹1K"
    assert V.compact_inr(450000) == "₹4.5L"
    assert V.compact_inr(20000000) == "₹2Cr"
    assert V.short_day("2026-12-07") == "07 Dec"
    assert "viz-empty" in V.bars_by_day(["2026-12-07"], [("a", "#000", [0])])
    assert V.cover_colour(3) == V.RED and V.cover_colour(10) == V.AMBER and V.cover_colour(30) == V.GREEN
