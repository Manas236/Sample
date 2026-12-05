"""
stockcalc.py — the stock arithmetic, and a LEAF (5 December 2026)
==================================================================
Balances, weighted-average cost and the "may this movement be posted?" check
for the Stores module (`stock.py`). **It imports nothing of ours** and takes
plain lists of movement dicts, so every rule below is tested without a request,
a store or a page (`tests/test_stock_calc.py`).

The movement is the only record. A balance is never stored: it is the replay of
every movement for an item, in order, and that is what makes "corrected by a
reversing entry, never edited in place" safe. Nothing can drift out of step
with the ledger, because there is nothing but the ledger.

Locations
---------
``"store"`` is the main store (godown). ``"project:<project id>"`` is a project
site. Material moves between them only through these kinds:

    inward    supplier -> store        at the rate on the receipt
    issue     store -> project         at the store's average cost at that moment
    return    project -> store         at the project's average cost at that moment
    consume   project -> used up       at the project's average cost at that moment
    reversal  the exact opposite of one earlier movement, at that movement's value

Weighted-average cost
---------------------
Each (item, location) carries a quantity and a value. An inward adds
``qty x rate`` to the store's value; every outward movement leaves at
``value / qty`` of the location it leaves. So the store's average moves only
when something is received (or a receipt is reversed), which is the ordinary
perpetual weighted-average method.

A reversal removes exactly the value its original moved, not the value at
today's average. Reversing the last entry therefore restores the balance and
the average to precisely what they were before it.

Order
-----
Movements replay by ``(date, seq)``: the business date first, then the order
they were posted in. A back-dated movement is placed where its date puts it,
and the check below replays the WHOLE history with it included, so a back-dated
issue that would have sent the store negative on some earlier day is refused
even though today's balance would cover it.
"""

EPS = 1e-9
STORE_LOC = "store"
KINDS = ("inward", "issue", "return", "consume", "reversal")


def proj_loc(project_id: str) -> str:
    return f"project:{project_id}"


def project_of(loc: str) -> str:
    """The project id of a site location, or "" for the store."""
    return loc.split(":", 1)[1] if str(loc).startswith("project:") else ""


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def legs(move: dict, original: dict = None) -> list:
    """
    [(location, +1 | -1), ...] — where a movement puts material and where it
    takes it from. A reversal's legs are its original's legs with the signs
    flipped, so it needs the original.
    """
    kind = move.get("kind")
    store, site = STORE_LOC, proj_loc(move.get("project_id") or "")
    if kind == "inward":
        return [(store, +1)]
    if kind == "issue":
        return [(store, -1), (site, +1)]
    if kind == "return":
        return [(site, -1), (store, +1)]
    if kind == "consume":
        return [(site, -1)]
    if kind == "reversal" and original is not None:
        return [(loc, -sign) for loc, sign in legs(original)]
    return []


def order_key(move: dict) -> tuple:
    return (str(move.get("date") or ""), int(move.get("seq") or 0))


class Replay:
    """
    One pass over a list of movements. After construction:

    ``balances``  {(item_id, loc): {"qty": float, "value": float}}
    ``values``    {move id: the value that movement moved}
    ``rows``      one ledger row per (movement, location) leg, in order:
                  {move, loc, qty_in, qty_out, value_in, value_out,
                   bal_qty, bal_value}
    ``error``     None, or the first point where a location went below zero:
                  {move, item_id, loc, short, date}
    """

    def __init__(self, moves):
        self.balances, self.values, self.rows, self.error = {}, {}, [], None
        by_id = {m.get("id"): m for m in moves}
        for m in sorted(moves, key=order_key):
            self._apply(m, by_id)

    def bal(self, item_id: str, loc: str) -> dict:
        return self.balances.setdefault((item_id, loc), {"qty": 0.0, "value": 0.0})

    def _apply(self, m, by_id):
        item, qty = m.get("item_id"), _num(m.get("qty"))
        original = by_id.get(m.get("reverses")) if m.get("kind") == "reversal" else None
        lg = legs(m, original)
        if not lg or qty <= 0:
            return
        if m.get("kind") == "inward":
            value = qty * _num(m.get("rate"))
        elif original is not None:
            value = self.values.get(original.get("id"), 0.0)
        else:
            src = self.bal(item, next(loc for loc, s in lg if s < 0))
            value = qty * (src["value"] / src["qty"]) if src["qty"] > EPS else 0.0
        self.values[m.get("id")] = value
        for loc, sign in lg:
            b = self.bal(item, loc)
            b["qty"] += sign * qty
            b["value"] += sign * value
            if abs(b["qty"]) < EPS:
                b["qty"], b["value"] = 0.0, 0.0
            if b["qty"] < -EPS and self.error is None:
                self.error = {"move": m, "item_id": item, "loc": loc,
                              "short": -b["qty"], "date": m.get("date")}
            self.rows.append({
                "move": m, "loc": loc,
                "qty_in": qty if sign > 0 else 0.0, "qty_out": qty if sign < 0 else 0.0,
                "value_in": value if sign > 0 else 0.0, "value_out": value if sign < 0 else 0.0,
                "bal_qty": b["qty"], "bal_value": b["value"]})


def balances(moves) -> dict:
    """{(item_id, loc): {"qty", "value"}} after every movement."""
    return Replay(moves).balances


def avg_cost(bal: dict) -> float:
    q = _num(bal.get("qty"))
    return _num(bal.get("value")) / q if q > EPS else 0.0


def check(moves, new_move) -> dict:
    """
    None if ``new_move`` can be posted, else the shortage it would cause:
    {"loc", "short", "date"} — the first location and day that would go below
    zero once the whole item history is replayed with it included.
    """
    item = new_move.get("item_id")
    same = [m for m in moves if m.get("item_id") == item]
    before = Replay(same).error
    after = Replay(same + [new_move]).error
    if after is None or before is not None:
        return None
    return {"loc": after["loc"], "short": after["short"], "date": after["date"]}


def is_low(store_qty: float, reorder_level: float) -> bool:
    """At or below the reorder level. A level of 0 (or blank) means not tracked."""
    level = _num(reorder_level)
    return level > 0 and _num(store_qty) <= level + EPS


def net_by_kind(moves, item_id=None, project_id=None, date_from="", date_to="") -> dict:
    """
    Net quantities per kind after reversals: {"inward", "issue", "return",
    "consume"}. A reversal subtracts from its original's kind, so a reversed
    consumption entry is not counted as consumed.
    """
    by_id = {m.get("id"): m for m in moves}
    out = {k: 0.0 for k in ("inward", "issue", "return", "consume")}
    for m in moves:
        kind, sign = m.get("kind"), 1
        base = m
        if kind == "reversal":
            base = by_id.get(m.get("reverses")) or {}
            kind, sign = base.get("kind"), -1
        if kind not in out:
            continue
        if item_id and m.get("item_id") != item_id:
            continue
        if project_id and (base.get("project_id") or "") != project_id:
            continue
        d = str(m.get("date") or "")
        if (date_from and d < date_from) or (date_to and d > date_to):
            continue
        out[kind] += sign * _num(m.get("qty"))
    return out
