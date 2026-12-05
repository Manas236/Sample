"""
stockcalc.py — the stock arithmetic, with no app, no store and no request.

Balance math, weighted-average cost, reversals, the never-below-zero check
and the reorder rule. The route tests in `test_stock.py` prove the same rules
reach the screens; these prove the rules.
"""

import pytest

import stockcalc as SC

P1, P2 = "p1", "p2"
SITE1 = SC.proj_loc(P1)


def mv(seq, kind, qty, date="2026-11-01", item="i1", rate=None, project="", reverses=""):
    return {"id": f"m{seq}", "seq": seq, "kind": kind, "qty": qty, "date": date,
            "item_id": item, "rate": rate, "project_id": project, "reverses": reverses}


def q(rp, loc, item="i1"):
    return round(rp.balances.get((item, loc), {"qty": 0})["qty"], 6)


def v(rp, loc, item="i1"):
    return round(rp.balances.get((item, loc), {"value": 0})["value"], 6)


# ── Balance math ────────────────────────────────────────────────────────────
def test_inward_issue_consume_return_move_quantities_between_locations():
    rp = SC.Replay([
        mv(1, "inward", 100, rate=10),
        mv(2, "issue", 60, project=P1),
        mv(3, "consume", 25, project=P1),
        mv(4, "return", 5, project=P1),
    ])
    assert q(rp, SC.STORE_LOC) == 45          # 100 - 60 + 5
    assert q(rp, SITE1) == 30                 # 60 - 25 - 5
    assert rp.error is None


def test_projects_are_separate_locations():
    rp = SC.Replay([mv(1, "inward", 50, rate=1), mv(2, "issue", 20, project=P1),
                    mv(3, "issue", 10, project=P2)])
    assert q(rp, SITE1) == 20
    assert q(rp, SC.proj_loc(P2)) == 10
    assert q(rp, SC.STORE_LOC) == 20


def test_items_never_mix():
    rp = SC.Replay([mv(1, "inward", 5, item="a", rate=1), mv(2, "inward", 7, item="b", rate=1)])
    assert q(rp, SC.STORE_LOC, "a") == 5 and q(rp, SC.STORE_LOC, "b") == 7


def test_movements_replay_in_date_order_then_posting_order():
    # Posted second but dated earlier: the inward lands first, so the issue is covered.
    rp = SC.Replay([mv(2, "issue", 10, date="2026-11-05", project=P1),
                    mv(1, "inward", 10, date="2026-11-01", rate=3)])
    assert rp.error is None and q(rp, SITE1) == 10


# ── Weighted-average cost ───────────────────────────────────────────────────
def test_weighted_average_cost_after_two_receipts():
    rp = SC.Replay([mv(1, "inward", 100, rate=10), mv(2, "inward", 50, rate=16)])
    b = rp.balances[("i1", SC.STORE_LOC)]
    assert SC.avg_cost(b) == pytest.approx(12.0)        # (1000 + 800) / 150
    assert v(rp, SC.STORE_LOC) == pytest.approx(1800)


def test_issue_leaves_at_average_and_does_not_move_the_average():
    rp = SC.Replay([mv(1, "inward", 100, rate=10), mv(2, "inward", 50, rate=16),
                    mv(3, "issue", 30, project=P1)])
    assert rp.values["m3"] == pytest.approx(360)          # 30 x 12
    assert SC.avg_cost(rp.balances[("i1", SC.STORE_LOC)]) == pytest.approx(12.0)
    assert v(rp, SITE1) == pytest.approx(360)


def test_a_receipt_after_an_issue_re_averages_only_what_is_left():
    rp = SC.Replay([mv(1, "inward", 10, rate=100), mv(2, "issue", 5, project=P1),
                    mv(3, "inward", 5, rate=160)])
    # 5 left at 100 + 5 at 160 = 1300 / 10
    assert SC.avg_cost(rp.balances[("i1", SC.STORE_LOC)]) == pytest.approx(130.0)
    # The site keeps the cost it was issued at.
    assert SC.avg_cost(rp.balances[("i1", SITE1)]) == pytest.approx(100.0)


def test_consumption_and_return_leave_the_site_at_the_sites_average():
    rp = SC.Replay([mv(1, "inward", 10, rate=100), mv(2, "issue", 4, project=P1),
                    mv(3, "inward", 10, rate=200), mv(4, "issue", 4, project=P1),
                    mv(5, "consume", 2, project=P1), mv(6, "return", 2, project=P1)])
    # Site received 4 @ 100 and 4 @ (600+2000)/14... store avg after m3 = (600+2000)/16
    store_avg_at_m4 = (600 + 2000) / 16
    site_avg = (400 + 4 * store_avg_at_m4) / 8
    assert rp.values["m5"] == pytest.approx(2 * site_avg)
    assert rp.values["m6"] == pytest.approx(2 * site_avg)
    assert q(rp, SITE1) == 4


def test_a_zero_rate_receipt_lowers_the_average():
    rp = SC.Replay([mv(1, "inward", 10, rate=10), mv(2, "inward", 10, rate=0)])
    assert SC.avg_cost(rp.balances[("i1", SC.STORE_LOC)]) == pytest.approx(5.0)


def test_value_is_cleared_when_quantity_reaches_zero():
    rp = SC.Replay([mv(1, "inward", 3, rate=33.33), mv(2, "issue", 3, project=P1)])
    assert q(rp, SC.STORE_LOC) == 0 and v(rp, SC.STORE_LOC) == 0


# ── Reversing entries ───────────────────────────────────────────────────────
def test_reversing_the_last_receipt_restores_quantity_value_and_average():
    base = [mv(1, "inward", 100, rate=10)]
    before = SC.Replay(base).balances[("i1", SC.STORE_LOC)].copy()
    rp = SC.Replay(base + [mv(2, "inward", 50, rate=16), mv(3, "reversal", 50, reverses="m2")])
    after = rp.balances[("i1", SC.STORE_LOC)]
    assert after["qty"] == pytest.approx(before["qty"])
    assert after["value"] == pytest.approx(before["value"])


def test_reversing_an_issue_puts_it_back_in_the_store_at_its_own_value():
    rp = SC.Replay([mv(1, "inward", 10, rate=50), mv(2, "issue", 4, project=P1),
                    mv(3, "reversal", 4, project=P1, reverses="m2")])
    assert q(rp, SC.STORE_LOC) == 10 and q(rp, SITE1) == 0
    assert v(rp, SC.STORE_LOC) == pytest.approx(500)


def test_reversing_a_consumption_returns_it_to_the_site():
    rp = SC.Replay([mv(1, "inward", 10, rate=5), mv(2, "issue", 10, project=P1),
                    mv(3, "consume", 6, project=P1), mv(4, "reversal", 6, project=P1, reverses="m3")])
    assert q(rp, SITE1) == 10


def test_reversal_legs_are_the_originals_with_signs_flipped():
    issue = mv(1, "issue", 1, project=P1)
    assert SC.legs(mv(2, "reversal", 1, project=P1, reverses="m1"), issue) == [
        (SC.STORE_LOC, +1), (SITE1, -1)]


def test_net_by_kind_subtracts_a_reversal_from_its_originals_kind():
    ms = [mv(1, "inward", 10, rate=1), mv(2, "issue", 8, project=P1),
          mv(3, "consume", 5, project=P1), mv(4, "reversal", 5, project=P1, reverses="m3"),
          mv(5, "consume", 3, project=P1), mv(6, "return", 1, project=P1)]
    n = SC.net_by_kind(ms, project_id=P1)
    assert n == {"inward": 0.0, "issue": 8.0, "return": 1.0, "consume": 3.0}
    assert SC.net_by_kind(ms)["inward"] == 10.0


def test_net_by_kind_honours_the_date_range():
    ms = [mv(1, "inward", 10, rate=1, date="2026-10-01"), mv(2, "inward", 5, rate=1, date="2026-11-10")]
    assert SC.net_by_kind(ms, date_from="2026-11-01")["inward"] == 5.0
    assert SC.net_by_kind(ms, date_to="2026-10-31")["inward"] == 10.0


# ── Nothing goes below zero ─────────────────────────────────────────────────
def test_check_refuses_an_issue_larger_than_store_stock():
    ms = [mv(1, "inward", 10, rate=1)]
    short = SC.check(ms, mv(2, "issue", 11, project=P1))
    assert short == {"loc": SC.STORE_LOC, "short": pytest.approx(1), "date": "2026-11-01"}


def test_check_allows_exactly_the_balance():
    assert SC.check([mv(1, "inward", 10, rate=1)], mv(2, "issue", 10, project=P1)) is None


def test_check_refuses_consumption_beyond_what_reached_the_site():
    ms = [mv(1, "inward", 10, rate=1), mv(2, "issue", 3, project=P1)]
    assert SC.check(ms, mv(3, "consume", 4, project=P1))["loc"] == SITE1
    # The other project has nothing at all.
    assert SC.check(ms, mv(3, "consume", 1, project=P2))["loc"] == SC.proj_loc(P2)


def test_check_refuses_a_back_dated_issue_the_store_could_not_cover_on_that_day():
    ms = [mv(1, "inward", 10, rate=1, date="2026-11-10")]
    short = SC.check(ms, mv(2, "issue", 5, date="2026-11-05", project=P1))
    assert short and short["date"] == "2026-11-05"


def test_check_refuses_reversing_a_receipt_that_was_already_issued():
    ms = [mv(1, "inward", 10, rate=1), mv(2, "issue", 8, project=P1)]
    assert SC.check(ms, mv(3, "reversal", 10, reverses="m1")) is not None


def test_check_only_reads_the_same_item():
    ms = [mv(1, "inward", 10, item="other", rate=1)]
    assert SC.check(ms, mv(2, "issue", 1, project=P1)) is not None


# ── Reorder rule ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("qty,level,low", [
    (5, 10, True), (10, 10, True), (10.0000000001, 10, True), (11, 10, False),
    (0, 0, False), (0, None, False), (0, "", False), (3, "4", True),
])
def test_is_low_means_at_or_below_a_set_level(qty, level, low):
    assert SC.is_low(qty, level) is low


def test_project_of_reads_the_site_location():
    assert SC.project_of(SITE1) == P1 and SC.project_of(SC.STORE_LOC) == ""
