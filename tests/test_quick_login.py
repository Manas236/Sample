"""
One-click demo login — quicklogin.py and its session half in auth.py.

What is pinned here:
  * OFF by default, and OFF means 404 on every /demo route;
  * a wrong, missing or unusable token is the same 404;
  * each offered role signs in as ITS existing user through the ordinary
    session, and the gate then treats that session exactly as it treats a
    password session of the same user (same permissions, nothing extra);
  * the Owner tier is not offered unless DEMO_QUICK_LOGIN_ROLES names it;
  * a picker session cannot change its password or manage users and roles;
  * an ordinary /login session is unaffected by any of it.
"""
import pytest
from werkzeug.security import check_password_hash

import auth
import quicklogin
from store import STORE

TOKEN = "Qk7rT2mZ9xW4pL8vN3cB6hY1dF5gJ0sA-_eRu"   # 38 chars, URL-safe
ROLES = ["role-director", "role-operation-head", "role-sales-manager",
         "role-purchase-manager", "role-accountant", "role-hr"]
PW = "demo-user-password"

# (url, permission) — one gated page per area, to compare the quick session's
# access with the role's permissions through the real gate.
PROBES = [("/boq/", "boq.view"), ("/employee/", "employee.view"),
          ("/receipt/", "receipt.view"), ("/stock/", "stock.view"),
          ("/purchase/", "purchase.view"), ("/settings/", "settings.edit"),
          ("/users", "admin.users")]


@pytest.fixture()
def demo_users(anon_client):
    """One single-role demo user per builtin role, the Owner included."""
    auth.ensure_builtin_roles()
    made = {}
    for rid in ROLES + ["role-owner"]:
        name = "qd-" + rid[5:]
        old = auth.find_user(name)
        if old:
            del STORE["users"][old["id"]]
        made[rid] = auth.create_user(name, f"Demo {rid[5:]}", PW, [rid],
                                     created_by="test")
        # The users table outlives _fresh_store, so another module's
        # single-role user may exist; the picker takes the EARLIEST, so make
        # these the earliest and the tests do not depend on run order.
        made[rid]["created_at"] = "2000-01-01 00:00"
    return made


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setenv("DEMO_QUICK_LOGIN", "true")
    monkeypatch.setenv("DEMO_LOGIN_TOKEN", TOKEN)
    monkeypatch.delenv("DEMO_QUICK_LOGIN_ROLES", raising=False)


def _pick(client, rid, token=TOKEN):
    return client.post(f"/demo/{token}", data={"role_id": rid})


def _text(r):
    return r.get_data(as_text=True)


# ── off, and wrong tokens ───────────────────────────────────────────────────

def test_the_code_default_is_off(anon_client, demo_users, monkeypatch):
    monkeypatch.delenv("DEMO_QUICK_LOGIN", raising=False)
    monkeypatch.setenv("DEMO_LOGIN_TOKEN", TOKEN)
    assert anon_client.get(f"/demo/{TOKEN}").status_code == 404
    assert _pick(anon_client, "role-hr").status_code == 404
    with anon_client.session_transaction() as s:
        assert auth.SESSION_KEY not in s


@pytest.mark.parametrize("flag", ["false", "0", "", "off"])
def test_flag_off_is_404(anon_client, demo_users, monkeypatch, flag):
    monkeypatch.setenv("DEMO_QUICK_LOGIN", flag)
    monkeypatch.setenv("DEMO_LOGIN_TOKEN", TOKEN)
    assert anon_client.get(f"/demo/{TOKEN}").status_code == 404
    assert _pick(anon_client, "role-hr").status_code == 404


@pytest.mark.parametrize("path", ["/demo", "/demo/", "/demo/wrong-token",
                                  f"/demo/{TOKEN[:-1]}", f"/demo/{TOKEN}x",
                                  f"/demo/{TOKEN.upper()}"])
def test_a_wrong_or_missing_token_is_404(anon_client, demo_users, on, path):
    assert anon_client.get(path).status_code == 404
    r = anon_client.post(path, data={"role_id": "role-hr"})
    assert r.status_code == 404
    with anon_client.session_transaction() as s:
        assert auth.SESSION_KEY not in s


@pytest.mark.parametrize("bad", ["short-token", "x" * 31, "has space " + "x" * 30,
                                 "slash/" + "x" * 30])
def test_an_unusable_configured_token_keeps_it_off(anon_client, demo_users,
                                                   monkeypatch, bad):
    monkeypatch.setenv("DEMO_QUICK_LOGIN", "true")
    monkeypatch.setenv("DEMO_LOGIN_TOKEN", bad)
    assert not quicklogin.enabled()
    assert anon_client.get(f"/demo/{bad}").status_code == 404


def test_switch_is_404_outside_a_picker_session(client, on):
    assert client.get("/demo/switch").status_code == 404


# ── the picker ──────────────────────────────────────────────────────────────

def test_the_picker_offers_every_role_but_the_owner_by_default(anon_client,
                                                              demo_users, on):
    r = anon_client.get(f"/demo/{TOKEN}")
    assert r.status_code == 200
    html = _text(r)
    for rid in ROLES:
        assert f'value="{rid}"' in html
        assert quicklogin.ROLE_LINES[rid] in html
    assert 'value="role-owner"' not in html
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["Referrer-Policy"] == "no-referrer"


def test_the_owner_cannot_be_picked_by_default(anon_client, demo_users, on):
    assert _pick(anon_client, "role-owner").status_code == 404
    with anon_client.session_transaction() as s:
        assert auth.SESSION_KEY not in s


def test_the_role_list_is_configurable(anon_client, demo_users, on, monkeypatch):
    monkeypatch.setenv("DEMO_QUICK_LOGIN_ROLES", "hr, Sales Manager ,role-owner")
    html = _text(anon_client.get(f"/demo/{TOKEN}"))
    offered = sorted(r["id"] for r, _ in quicklogin.offered())
    assert offered == ["role-hr", "role-owner", "role-sales-manager"]
    assert 'value="role-director"' not in html
    assert _pick(anon_client, "role-director").status_code == 404


def test_a_role_without_a_demo_user_has_no_card(anon_client, demo_users, on):
    for u in STORE["users"].values():            # every HR-only user, not just ours:
        if list(u.get("role_ids") or []) == ["role-hr"]:   # the users table
            u["active"] = False                             # outlives _fresh_store
    html = _text(anon_client.get(f"/demo/{TOKEN}"))
    assert 'value="role-hr"' not in html
    assert _pick(anon_client, "role-hr").status_code == 404


def test_the_picker_text_has_no_em_dash(anon_client, demo_users, on):
    html = _text(anon_client.get(f"/demo/{TOKEN}"))
    assert "—" not in html and "&mdash;" not in html


# ── signing in ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rid", ROLES)
def test_each_role_signs_in_as_its_own_user_with_its_own_permissions(
        anon_client, demo_users, on, rid):
    r = _pick(anon_client, rid)
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    user = demo_users[rid]
    with anon_client.session_transaction() as s:
        assert s[auth.SESSION_KEY] == user["id"]
        assert s[auth.QUICK_LOGIN_KEY] is True
    # Nothing was added to the user or the role.
    assert STORE["users"][user["id"]]["role_ids"] == [rid]
    held = auth.permissions_of(STORE["users"][user["id"]])
    assert held == set(STORE["roles"][rid]["permissions"])

    for url, perm in PROBES:
        got = anon_client.get(url).status_code
        if url == "/users":
            assert got == 403, f"{rid}: /users must be refused in a demo session"
        elif perm in held:
            assert got == 200, f"{rid}: {url} needs {perm}, which the role holds"
        else:
            assert got == 403, f"{rid}: {url} needs {perm}, which the role lacks"


def test_the_quick_session_matches_a_password_session_of_the_same_user(
        anon_client, demo_users, on):
    """Same user, two doors: every probe answers the same, bar the blocked set."""
    import app as app_module
    rid = "role-operation-head"
    _pick(anon_client, rid)
    quick = {u: anon_client.get(u).status_code for u, _ in PROBES if u != "/users"}
    with app_module.app.test_client() as c:
        c.post("/login", data={"username": demo_users[rid]["username"], "password": PW})
        normal = {u: c.get(u).status_code for u, _ in PROBES if u != "/users"}
    assert quick == normal


def test_the_chip_says_demo_session_and_switch_role_goes_back(anon_client,
                                                              demo_users, on):
    _pick(anon_client, "role-sales-manager")
    html = _text(anon_client.get("/"))
    assert "Demo session" in html and 'href="/demo/switch"' in html
    assert TOKEN not in html
    r = anon_client.get("/demo/switch")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert TOKEN not in r.headers["Location"]


def test_picking_again_switches_role(anon_client, demo_users, on):
    _pick(anon_client, "role-hr")
    _pick(anon_client, "role-accountant")
    with anon_client.session_transaction() as s:
        assert s[auth.SESSION_KEY] == demo_users["role-accountant"]["id"]
        assert s[auth.QUICK_LOGIN_KEY] is True


def test_switching_the_flag_off_ends_a_running_demo_session(anon_client,
                                                            demo_users, on,
                                                            monkeypatch):
    _pick(anon_client, "role-director")
    assert anon_client.get("/").status_code == 200
    monkeypatch.setenv("DEMO_QUICK_LOGIN", "false")
    r = anon_client.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    with anon_client.session_transaction() as s:
        assert auth.SESSION_KEY not in s


# ── what a demo session may not do ──────────────────────────────────────────

def test_a_demo_session_cannot_change_its_password(anon_client, demo_users, on):
    _pick(anon_client, "role-director")
    uid = demo_users["role-director"]["id"]
    before = STORE["users"][uid]["password_hash"]
    page = _text(anon_client.get("/account"))
    assert 'name="new_password"' not in page
    r = anon_client.post("/account", data={
        "current_password": PW, "new_password": "brand-new-password",
        "confirm_password": "brand-new-password"})
    assert r.status_code == 200
    assert "switched off in a demo session" in _text(r)
    assert STORE["users"][uid]["password_hash"] == before
    assert check_password_hash(STORE["users"][uid]["password_hash"], PW)


@pytest.mark.parametrize("url", ["/users", "/users/create", "/roles",
                                 "/roles/create"])
def test_a_demo_director_cannot_manage_users_or_roles(anon_client, demo_users,
                                                      on, url):
    _pick(anon_client, "role-director")
    assert anon_client.get(url).status_code == 403
    target = demo_users["role-hr"]["id"]
    for path in (f"/users/edit/{target}", f"/users/deactivate/{target}"):
        assert anon_client.post(path, data={"password": "x" * 12}).status_code == 403
    assert STORE["users"][target]["active"] is True


def test_the_nav_does_not_offer_what_a_demo_session_is_refused(anon_client,
                                                               demo_users, on):
    _pick(anon_client, "role-director")
    html = _text(anon_client.get("/"))
    assert 'href="/users"' not in html


# ── an ordinary session is untouched ────────────────────────────────────────

def test_normal_login_is_unaffected(anon_client, demo_users, on):
    r = anon_client.post("/login", data={"username": "qd-director", "password": PW})
    assert r.status_code == 302
    with anon_client.session_transaction() as s:
        assert auth.QUICK_LOGIN_KEY not in s
    html = _text(anon_client.get("/"))
    assert "Demo session" not in html and "/demo/switch" not in html
    assert anon_client.get("/users").status_code == 200
    assert anon_client.get("/demo/switch").status_code == 404
    r = anon_client.post("/account", data={
        "current_password": PW, "new_password": "brand-new-password",
        "confirm_password": "brand-new-password"})
    assert "Your password has been changed." in _text(r)


def test_normal_login_works_with_the_flag_off(anon_client, demo_users,
                                              monkeypatch):
    monkeypatch.delenv("DEMO_QUICK_LOGIN", raising=False)
    r = anon_client.post("/login", data={"username": "qd-hr", "password": PW})
    assert r.status_code == 302
    assert anon_client.get("/employee/").status_code == 200


def test_the_picker_escapes_a_role_name_and_prints_no_raw_entity(anon_client,
                                                                 demo_users, on):
    """test_entity_fallbacks.py skips the picker (OFF there); this is its sweep."""
    STORE["roles"]["role-hr"]["name"] = '<script>x</script> & "HR"'
    html = _text(anon_client.get(f"/demo/{TOKEN}"))
    assert "<script>x</script>" not in html
    assert "&lt;script&gt;x&lt;/script&gt; &amp; &quot;HR&quot;" in html
    assert "&amp;mdash;" not in html and "&amp;amp;" not in html


# ── role cards on /login (6 December 2026) ──────────────────────────────────

@pytest.fixture()
def on_no_token(monkeypatch):
    monkeypatch.setenv("DEMO_QUICK_LOGIN", "true")
    monkeypatch.delenv("DEMO_LOGIN_TOKEN", raising=False)
    monkeypatch.delenv("DEMO_QUICK_LOGIN_ROLES", raising=False)


def _card(client, rid):
    return client.post("/login/role", data={"role_id": rid})


def test_login_shows_no_cards_when_off(anon_client, demo_users, monkeypatch):
    monkeypatch.delenv("DEMO_QUICK_LOGIN", raising=False)
    html = _text(anon_client.get("/login"))
    assert "ql-pick" not in html and "/login/role" not in html
    assert _card(anon_client, "role-hr").status_code == 404
    with anon_client.session_transaction() as s:
        assert auth.SESSION_KEY not in s


def test_login_page_is_unchanged_when_off(anon_client, demo_users, monkeypatch):
    """Off, the extra renderer adds nothing: same page as with no renderer."""
    monkeypatch.delenv("DEMO_QUICK_LOGIN", raising=False)
    with_hook = _text(anon_client.get("/login"))
    monkeypatch.setattr(auth, "_LOGIN_EXTRAS", [])
    without = _text(anon_client.get("/login"))
    assert with_hook == without


def test_login_shows_every_role_but_the_owner_without_a_token(anon_client,
                                                              demo_users,
                                                              on_no_token):
    html = _text(anon_client.get("/login"))
    assert 'name="password"' in html            # the password form is still there
    assert 'action="/login/role"' in html
    for rid in ROLES:
        assert f'value="{rid}"' in html
        assert quicklogin.ROLE_LINES[rid] in html
    assert 'value="role-owner"' not in html
    assert "—" not in html and "&mdash;" not in html
    # The token picker stays off without a token.
    assert anon_client.get("/demo/").status_code == 404


@pytest.mark.parametrize("rid", ROLES)
def test_a_login_card_signs_in_as_that_roles_demo_user(anon_client, demo_users,
                                                       on_no_token, rid):
    r = _card(anon_client, rid)
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    with anon_client.session_transaction() as s:
        assert s[auth.SESSION_KEY] == demo_users[rid]["id"]
        assert s[auth.QUICK_LOGIN_KEY] is True
    assert anon_client.get("/users").status_code == 403


def test_a_login_card_refuses_the_owner_and_unknown_roles(anon_client,
                                                          demo_users,
                                                          on_no_token):
    for rid in ("role-owner", "role-nope", ""):
        assert _card(anon_client, rid).status_code == 404
    with anon_client.session_transaction() as s:
        assert auth.SESSION_KEY not in s


def test_login_role_is_post_only(anon_client, demo_users, on_no_token):
    assert anon_client.get("/login/role").status_code != 200
    with anon_client.session_transaction() as s:
        assert auth.SESSION_KEY not in s


def test_switch_role_from_a_card_session_goes_to_login(anon_client, demo_users,
                                                       on_no_token):
    _card(anon_client, "role-hr")
    html = _text(anon_client.get("/"))
    assert "Demo session" in html and 'href="/demo/switch"' in html
    r = anon_client.get("/demo/switch")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    page = _text(anon_client.get("/login"))
    assert 'value="role-accountant"' in page
    _card(anon_client, "role-accountant")
    with anon_client.session_transaction() as s:
        assert s[auth.SESSION_KEY] == demo_users["role-accountant"]["id"]


def test_flag_off_ends_a_card_session(anon_client, demo_users, on_no_token,
                                      monkeypatch):
    _card(anon_client, "role-director")
    assert anon_client.get("/").status_code == 200
    monkeypatch.setenv("DEMO_QUICK_LOGIN", "false")
    r = anon_client.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_login_cards_escape_a_role_name(anon_client, demo_users, on_no_token):
    STORE["roles"]["role-hr"]["name"] = '<script>x</script> & "HR"'
    html = _text(anon_client.get("/login"))
    assert "<script>x</script>" not in html
    assert "&lt;script&gt;x&lt;/script&gt; &amp; &quot;HR&quot;" in html
