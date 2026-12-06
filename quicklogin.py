"""
quicklogin.py — one-click role login for a demo box (5 December 2026)
=====================================================================

6 December 2026: the same cards are drawn on ``/login`` itself (under the
password form) whenever ``DEMO_QUICK_LOGIN`` is on, posting to
``POST /login/role``; no token is needed for those. See the bottom of this file.

A page at ``GET /demo/<token>`` with one card per role. Clicking a card signs
the visitor in as **that role's existing demo user**, through
``auth.login_user()`` — the same call /login makes after checking a password —
so the session is an ordinary one: same user record, same roles, same
permissions, same gate. No user and no role is created here, and nothing in
this file grants a permission.

Configuration, all in ``.env``, all read on every request:

``DEMO_QUICK_LOGIN``
    ``true`` switches the picker on. **Code default: OFF.** Off, every route
    here answers a plain 404, and a session that came in through the picker is
    signed out on its next request (``auth._gate()``).

``DEMO_LOGIN_TOKEN``
    The secret in the URL. Random, URL-safe, at least ``MIN_TOKEN_LEN``
    characters; anything shorter or with other characters counts as unset and
    keeps the picker off. Compared in constant time. A wrong or missing token
    is the same plain 404 as the switch being off, so the URL space says
    nothing about whether the feature exists.

``DEMO_QUICK_LOGIN_ROLES``
    Comma-separated roles to offer, each matched against a role's id
    (``role-director``), its slug (``director``) or its name (``Director``),
    case-insensitive. **Unset or blank: every role except the Owner tier**
    (a role holding ``admin.roles``, the same test ``auth.is_owner()`` uses).

A role is offered only when exactly that role has an active user — the first
by creation time whose only role it is. A role with no such user has no card.

What a picker session may NOT do is in ``auth.py`` (``QUICK_LOGIN_BLOCKED``,
the ``/account`` password guard), because the gate is there.

Not a security boundary on its own: anybody holding the link is signed in.
It is for a demo box whose data is fictional and is reset from a snapshot
(``tools/demo_snapshot.py``). nginx rate-limits ``/demo/`` on the demo box.
"""
from __future__ import annotations

import hmac
import os
import re

from flask import Blueprint, redirect, request, session, url_for
from werkzeug.exceptions import NotFound

import auth
import branding as B
import pipeline as P
from store import STORE

quicklogin_bp = Blueprint("quicklogin", __name__)

MIN_TOKEN_LEN = 32
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# One line per builtin role, shown on its card. Plain text: no em dashes.
ROLE_LINES = {
    "role-owner":            "Full control, including users, roles and company settings.",
    "role-director":         "Runs the business: sales, projects, billing, purchase, stores and HR.",
    "role-operation-head":   "Runs execution: BOQs, measurements, RA bills, challans and stores.",
    "role-sales-manager":    "Prepares quotations, proformas and tax invoices for clients.",
    "role-purchase-manager": "Raises purchase orders, receives material and issues stock.",
    "role-accountant":       "Records receipts and reviews invoices, RA bills and purchases.",
    "role-hr":               "Looks after employees, attendance and site expenses.",
}
_ORDER = list(ROLE_LINES)


# ── configuration ────────────────────────────────────────────────────────────

def configured_token() -> str:
    """The token from the environment, or "" when it is unusable."""
    tok = (os.getenv("DEMO_LOGIN_TOKEN") or "").strip()
    if len(tok) < MIN_TOKEN_LEN or not _TOKEN_RE.match(tok):
        return ""
    return tok


def enabled() -> bool:
    return auth.quick_login_on() and bool(configured_token())


def token_ok(given: str) -> bool:
    expected = configured_token()
    if not expected:
        return False
    return hmac.compare_digest((given or "").encode(), expected.encode())


def _role_slug(role_id: str) -> str:
    return role_id[5:] if role_id.startswith("role-") else role_id


def _is_owner_tier(role: dict) -> bool:
    return "admin.roles" in (role.get("permissions") or [])


def allowed_roles() -> list[dict]:
    """The stored roles to offer, in a fixed order (builtins first)."""
    roles = list((STORE.get("roles") or {}).values())
    raw = (os.getenv("DEMO_QUICK_LOGIN_ROLES") or "").strip()
    if raw:
        wanted = {w.strip().lower() for w in raw.split(",") if w.strip()}
        picked = [r for r in roles
                  if {r.get("id", "").lower(), _role_slug(r.get("id", "")).lower(),
                      (r.get("name") or "").lower()} & wanted]
    else:
        picked = [r for r in roles if not _is_owner_tier(r)]

    def key(r):
        rid = r.get("id", "")
        return (_ORDER.index(rid) if rid in _ORDER else len(_ORDER),
                (r.get("name") or "").lower())
    return sorted(picked, key=key)


def demo_user_for(role_id: str):
    """The active user whose only role is `role_id`, earliest first."""
    users = [u for u in auth.users().values()
             if u.get("active") and list(u.get("role_ids") or []) == [role_id]]
    users.sort(key=lambda u: (u.get("created_at") or "", u.get("username") or ""))
    return users[0] if users else None


def offered() -> list[tuple[dict, dict]]:
    """(role, user) pairs for the picker: allowed roles that have a demo user."""
    out = []
    for role in allowed_roles():
        user = demo_user_for(role.get("id", ""))
        if user is not None:
            out.append((role, user))
    return out


# ── responses ────────────────────────────────────────────────────────────────

def _not_found():
    """A real 404. `abort(404)` would reach app.py's handler, which redirects."""
    return NotFound().get_response()


def _private(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


PICKER_STYLES = """
<style>
  .auth-card { max-width: 760px; }
  .ql-intro { margin: 0 0 1rem; color: #4b5563; font-size: .9rem; text-align: center; }
  .ql-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
             gap: .75rem; }
  .ql-grid form { margin: 0; }
  .ql-card { display: block; width: 100%; height: 100%; text-align: left;
             background: #fff; border: 1px solid #e5e7eb; border-radius: 10px;
             padding: .85rem 1rem; cursor: pointer; font: inherit; color: inherit;
             transition: border-color .15s, box-shadow .15s; }
  .ql-card:hover, .ql-card:focus { border-color: #2563EB;
             box-shadow: 0 2px 8px rgba(0,0,0,.08); outline: none; }
  .ql-role { display: block; font-weight: 700; font-size: 1rem; margin-bottom: .3rem; }
  .ql-line { display: block; font-size: .82rem; color: #6b7280; line-height: 1.35; }
  .ql-empty { text-align: center; color: #6b7280; }
</style>
"""


def _picker_page(token: str) -> str:
    cards = []
    for role, _user in offered():
        rid = role.get("id", "")
        line = ROLE_LINES.get(rid) or (
            f"{len(role.get('permissions') or [])} permissions.")
        cards.append(
            f'<form method="post" action="{P.esc(url_for("quicklogin.picker", token=token))}">'
            f'<input type="hidden" name="role_id" value="{P.esc(rid)}"/>'
            f'<button class="ql-card" type="submit">'
            f'<span class="ql-role">{P.esc(role.get("name") or rid)}</span>'
            f'<span class="ql-line">{P.esc(line)}</span>'
            f'</button></form>')
    if cards:
        grid = f'<div class="ql-grid">{"".join(cards)}</div>'
    else:
        grid = '<p class="ql-empty">No demo roles are available.</p>'
    body = (f"{PICKER_STYLES}"
            f'<p class="ql-intro">Pick a role to explore the demo. '
            f'Each card signs you in as that role&#39;s demo user.</p>'
            f"{grid}")
    return auth._standalone("Demo", body, foot="Demo data only.")


# ── routes ───────────────────────────────────────────────────────────────────

# `/demo` and `/demo/` (no token) and every deeper path land here too, so the
# whole of /demo/ answers the same plain 404 when the token is not right, rather
# than app.py's redirect-to-dashboard 404 handler. `/demo/switch` is a static
# rule and wins over the `path` converter.
@quicklogin_bp.route("/demo/", defaults={"token": ""}, methods=["GET", "POST"],
                     strict_slashes=False)
@quicklogin_bp.route("/demo/<path:token>", methods=["GET", "POST"])
def picker(token: str):
    """GET: the role cards. POST: sign in as the chosen role's demo user."""
    if not enabled() or not token_ok(token):
        return _not_found()

    if request.method == "POST":
        rid = (request.form.get("role_id") or "").strip()
        match = next(((r, u) for r, u in offered() if r.get("id") == rid), None)
        if match is None:
            return _not_found()
        auth.login_user(match[1])
        session[auth.QUICK_LOGIN_KEY] = True
        return _private(redirect(url_for("dashboard.index")))

    from flask import make_response
    return _private(make_response(_picker_page(token)))


@quicklogin_bp.route("/demo/switch")
def switch():
    """'Switch role' from the nav: back to /login, for a picker session only.

    6 December 2026: the role cards live on /login, so that is where switching
    goes; the token is no longer needed for it. A GET does not end the session
    (a prefetcher would): picking another card replaces it.
    """
    if not auth.quick_login_on() or not auth.is_quick_session():
        return _not_found()
    return _private(redirect(url_for("auth.login")))


# ── role cards on /login (6 December 2026) ───────────────────────────────────
# The cards sit under the ordinary username/password form whenever
# DEMO_QUICK_LOGIN is on. No token: the demo box is driven by one person in
# front of a prospect, and a secret URL was one more thing to get wrong there.
# Same sign-in as the picker (login_user() as the role's existing demo user,
# QUICK_LOGIN_KEY set), so every restriction in auth.py applies unchanged.

LOGIN_CARD_STYLES = """
<style>
  .ql-or { display: flex; align-items: center; gap: .6rem; margin: 1.25rem 0 .75rem;
           color: #8b93a1; font-size: .75rem; text-transform: uppercase;
           letter-spacing: .05em; }
  .ql-or::before, .ql-or::after { content: ""; flex: 1; border-top: 1px solid #e5e7eb; }
  .ql-list { display: grid; gap: .5rem; }
  .ql-list form { margin: 0; }
  .ql-pick { display: block; width: 100%; text-align: left; background: #fff;
             border: 1px solid #e5e7eb; border-radius: 8px; padding: .6rem .8rem;
             cursor: pointer; font: inherit; color: inherit;
             transition: border-color .15s, box-shadow .15s; }
  .ql-pick:hover, .ql-pick:focus { border-color: #2563EB;
             box-shadow: 0 2px 8px rgba(0,0,0,.08); outline: none; }
  .ql-pick b { display: block; font-size: .92rem; }
  .ql-pick span { display: block; font-size: .76rem; color: #6b7280; line-height: 1.3;
                  margin-top: .15rem; }
  /* A laptop: the card widens and the roles sit three to a row; the password
     form keeps its usual width. Only drawn while the cards are on. */
  @media (min-width: 800px) {
    .auth-card { max-width: 760px; }
    .auth-card > form { max-width: 380px; margin-left: auto; margin-right: auto; }
    .ql-list { grid-template-columns: repeat(3, 1fr); }
    .ql-pick { height: 100%; display: flex; flex-direction: column;
               justify-content: flex-start; }
  }
</style>
"""


def login_cards_html() -> str:
    """The role cards for /login, or "" when the demo login is off or empty."""
    if not auth.quick_login_on():
        return ""
    pairs = offered()
    if not pairs:
        return ""
    action = P.esc(url_for("quicklogin.login_role"))
    cards = []
    for role, _user in pairs:
        rid = role.get("id", "")
        line = ROLE_LINES.get(rid) or (
            f"{len(role.get('permissions') or [])} permissions.")
        cards.append(
            f'<form method="post" action="{action}">'
            f'<input type="hidden" name="role_id" value="{P.esc(rid)}"/>'
            f'<button class="ql-pick" type="submit">'
            f'<b>{P.esc(role.get("name") or rid)}</b>'
            f'<span>{P.esc(line)}</span>'
            f'</button></form>')
    return (f"{LOGIN_CARD_STYLES}"
            f'<div class="ql-or">Or explore as a role</div>'
            f'<div class="ql-list">{"".join(cards)}</div>')


auth.register_login_extra(login_cards_html)


@quicklogin_bp.route("/login/role", methods=["POST"])
def login_role():
    """A role card on /login: sign in as that role's demo user."""
    if not auth.quick_login_on():
        return _not_found()
    rid = (request.form.get("role_id") or "").strip()
    match = next(((r, u) for r, u in offered() if r.get("id") == rid), None)
    if match is None:
        return _not_found()
    auth.login_user(match[1])
    session[auth.QUICK_LOGIN_KEY] = True
    return _private(redirect(url_for("dashboard.index")))
