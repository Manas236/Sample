"""
Client branding — /settings/branding (4 December 2026).

A runtime overlay on the company NAME and LOGO, switched by an admin. What is
held here:

* admin only: Owner and Director (`settings.edit`) may open and post the page;
  every other built-in role gets a 403 on BOTH, and a refused POST changes
  nothing;
* ON: the client's name and logo replace the configured ones in the nav, the
  sign-in page, tab titles, the dashboard, footers, the public page and on a
  printed document's letterhead and "For …" line — without touching the
  configured "company" / "logo" records;
* ON with no client logo prints NO logo — never the configured company's;
* OFF: exactly as before, and every pinned PRINT golden still passes after the
  switch has been turned on and back off through the route;
* a bad file (wrong type, a renamed file, an SVG with a script or a link, an
  SVG with entities) and a file over 2 MB are refused, and the record is not
  changed.
"""

import base64
import io

import pytest

import auth
import branding as B
import settings as settings_mod
from store import STORE

import test_print_golden as TPG
from test_print_golden import (pinned_identity, golden, golden_ra,  # noqa: F401 (fixtures)
                               golden_dc, golden_ms)

URL = "/settings/branding"
CLIENT_NAME = "Test Renewables"


# ── helpers ──────────────────────────────────────────────────────────────────
def _png(size=(120, 60), colour=(20, 120, 220, 255)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGBA", size, colour).save(out, "PNG")
    return out.getvalue()


def _file(data: bytes, name: str):
    return (io.BytesIO(data), name)


GOOD_SVG = (b'<?xml version="1.0"?>\n<!-- a comment that must not survive -->\n'
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 40">'
            b'<rect width="100" height="40" fill="#0a7"/>'
            b'<text x="8" y="26" font-size="16" fill="#fff">TR</text></svg>')


@pytest.fixture(autouse=True)
def _switch_off_afterwards():
    """The overlay is a module global: never let it leak into another test."""
    yield
    STORE["settings"].pop(settings_mod.CLIENT_BRANDING_RECORD, None)
    B.apply_client_branding({})


def _post(client, **over):
    data = {"cb_name": CLIENT_NAME, "cb_on": "1"}
    data.update(over)
    data = {k: v for k, v in data.items() if v is not None}
    return client.post(URL, data=data, content_type="multipart/form-data")


def _record():
    return STORE["settings"].get(settings_mod.CLIENT_BRANDING_RECORD)


def _client_as(role_slug):
    import app as app_module
    name = f"cb-{role_slug}"
    user = auth.find_user(name) or auth.create_user(
        name, name, f"pw-{name}-12345", [f"role-{role_slug}"], created_by="test")
    c = app_module.app.test_client()
    with c.session_transaction() as sess:
        sess[auth.SESSION_KEY] = user["id"]
    return c


# ── admin only ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("role", ["owner", "director"])
def test_the_admin_tier_may_open_and_save(client, role):
    c = _client_as(role)
    assert c.get(URL).status_code == 200
    r = _post(c)
    assert r.status_code == 302 and _record()["on"] is True


@pytest.mark.parametrize("role", ["operation-head", "hr", "sales-manager",
                                  "purchase-manager", "accountant"])
def test_every_other_role_is_refused_on_get_and_post(client, role):
    c = _client_as(role)
    assert c.get(URL).status_code == 403
    r = _post(c)
    assert r.status_code == 403
    assert _record() is None and not B.client_branding_on()


def test_the_settings_page_shows_the_section_to_the_admin(client):
    html = client.get("/settings/").get_data(as_text=True)
    assert "Client Branding" in html and URL in html


# ── ON ───────────────────────────────────────────────────────────────────────
def test_on_replaces_the_name_and_logo_everywhere_without_touching_the_config(client):
    configured_name = B.COMPANY_NAME
    company_before = dict(STORE["settings"].get(settings_mod.RECORD_ID) or {})
    logo_before = dict(STORE["settings"].get(settings_mod.LOGO_RECORD) or {})

    r = _post(client, cb_logo=_file(_png(), "client.png"))
    assert r.status_code == 302
    assert B.client_branding_on() and B.COMPANY_NAME == CLIENT_NAME
    client_logo = _record()["logo"]["nav"]
    assert client_logo.startswith("data:image/png;base64,")

    # The configuration is untouched, and the settings form still shows it.
    assert (STORE["settings"].get(settings_mod.RECORD_ID) or {}) == company_before
    assert (STORE["settings"].get(settings_mod.LOGO_RECORD) or {}) == logo_before
    assert B.current_settings()["COMPANY_NAME"] == configured_name

    dash = client.get("/").get_data(as_text=True)
    assert f"<title>Dashboard &middot; {CLIENT_NAME}</title>" in dash
    assert client_logo in dash                       # the nav mark
    assert CLIENT_NAME in dash.split("<footer", 1)[-1]   # the footer
    if configured_name:
        assert configured_name not in dash

    anon = _anon()
    login = anon.get("/login").get_data(as_text=True)
    assert CLIENT_NAME.upper() in login.upper() and f"&middot; {CLIENT_NAME}</title>" in login
    landing = anon.get("/welcome/").get_data(as_text=True)
    assert f"<title>{CLIENT_NAME}" in landing


def test_on_reaches_the_printed_letterhead_and_the_signature_line(client, golden):
    _post(client, cb_logo=_file(_png(), "client.png"))
    doc_logo = _record()["logo"]["doc"]
    for url in (f"/invoice/view/{TPG.GOLD_TI}", f"/purchase/view/{TPG.GOLD_PO}",
                f"/proforma/view/{TPG.GOLD_PI}", f"/quotation/view/{TPG.GOLD_Q}"):
        html = client.get(url).get_data(as_text=True)
        assert doc_logo in html, url                         # the letterhead's logo slot
        assert "Test Renewables" in html and "Renewables</span>" in html, url  # two-tone name
        assert f"For {CLIENT_NAME}" in html, url             # the signature line


def test_on_with_no_logo_shows_the_name_and_no_logo_at_all(client):
    # Give the configured company a logo first, so "no logo" is a real claim.
    import logo as LG
    from werkzeug.datastructures import FileStorage
    rec, err = LG.encode(FileStorage(io.BytesIO(_png()), "co.png"))
    assert not err
    settings_mod.save_logo(rec)
    try:
        _post(client)
        assert B.client_branding_on() and not B.has_logo()
        html = client.get("/").get_data(as_text=True)
        assert rec["nav"] not in html and rec["doc"] not in html
        assert B.HEAD_ICON.startswith('<link rel="icon" href="data:image/svg+xml')  # monogram
    finally:
        settings_mod.save_logo({})


def test_an_svg_logo_is_accepted_cleaned_and_served(client):
    r = _post(client, cb_logo=_file(GOOD_SVG, "client.svg"))
    assert r.status_code == 302
    uri = _record()["logo"]["doc"]
    assert uri.startswith("data:image/svg+xml;base64,")
    svg = base64.b64decode(uri.split(",", 1)[1])
    assert b"<rect" in svg and b"comment" not in svg and b"<?xml" not in svg
    assert uri in client.get("/").get_data(as_text=True)


def test_switching_is_instant_and_off_restores_exactly(client):
    before = client.get("/").get_data(as_text=True)
    _post(client, cb_logo=_file(_png(), "client.png"))
    assert CLIENT_NAME in client.get("/").get_data(as_text=True)
    r = _post(client, cb_on=None)                      # unticked = off
    assert r.status_code == 302 and _record()["on"] is False
    assert client.get("/").get_data(as_text=True) == before


def test_the_name_is_required_trimmed_and_capped(client):
    r = _post(client, cb_name="   ")
    assert r.status_code == 200 and "Type the client" in r.get_data(as_text=True)
    assert _record() is None
    r = _post(client, cb_name="x" * 61)
    assert r.status_code == 200 and _record() is None
    _post(client, cb_name="  Test    Renewables  ")
    assert _record()["name"] == CLIENT_NAME


# ── bad files ────────────────────────────────────────────────────────────────
BAD_FILES = [
    (b"GIF89a\x01\x00\x01\x00\x00\x00\x00;", "logo.gif", "is not a"),
    (b"<script>alert(1)</script>", "logo.png", "really"),
    (_png(), "logo.svg", "really a PNG"),
    (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
     "logo.svg", "<script>"),
    (b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>',
     "logo.svg", "event handler"),
    (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
     b'<image xlink:href="https://evil.example/x.png"/></svg>', "logo.svg", "outside"),
    (b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect/></a></svg>',
     "logo.svg", "script link"),
    (b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div/></foreignObject></svg>',
     "logo.svg", "foreignObject"),
    (b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x "boom">]>'
     b'<svg xmlns="http://www.w3.org/2000/svg"><text>&x;</text></svg>', "logo.svg", "DTD"),
    (b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(https://e.example/a.css);'
     b'</style></svg>', "logo.svg", "outside"),
    (b"not xml at all", "logo.svg", "could not be read"),
]


@pytest.mark.parametrize("data,name,why", BAD_FILES, ids=[f"{n}:{w}" for _d, n, w in BAD_FILES])
def test_a_bad_file_is_refused_and_nothing_changes(client, data, name, why):
    r = _post(client, cb_logo=_file(data, name))
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "alert-error" in html and why.replace("<", "&lt;").replace(">", "&gt;") in html, html[:0]
    assert _record() is None and not B.client_branding_on()


def test_an_oversize_file_is_refused(client):
    big = _png() + b"\x00" * (2 * 1024 * 1024)
    r = _post(client, cb_logo=_file(big, "logo.png"))
    assert r.status_code == 200
    assert "limit is 2 MB" in r.get_data(as_text=True)
    assert _record() is None


# ── OFF: the printed documents do not move ───────────────────────────────────
def _flip_on_then_off(client):
    assert _post(client, cb_logo=_file(_png(), "client.png")).status_code == 302
    assert B.client_branding_on()
    assert _post(client, cb_on=None).status_code == 302
    assert not B.client_branding_on()


def test_print_goldens_hold_after_on_then_off(client, golden, golden_ra):
    _flip_on_then_off(client)
    TPG.test_the_tax_invoice_document_is_unchanged(client, golden)
    TPG.test_the_proforma_document_is_unchanged(client, golden)
    TPG.test_the_purchase_order_document_is_unchanged(client, golden)
    TPG.test_the_ra_bill_document_matches_its_recorded_baseline(client, golden_ra)


def test_challan_and_measurement_goldens_hold_after_on_then_off(client, golden_dc, golden_ms):
    _flip_on_then_off(client)
    TPG.test_the_delivery_challan_document_matches_its_recorded_baseline(client, golden_dc)
    TPG.test_the_joint_measurement_sheet_matches_its_recorded_baseline(client, golden_ms)


def _anon():
    import app as app_module
    return app_module.app.test_client()
