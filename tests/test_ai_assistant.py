"""
The Ask assistant (ai/ package + ask.py), 8 December 2026.

No test here reaches a model provider: `ai.providers._open` is replaced with a
refusal around every test, and the pages run on the `fake` provider, which is
deterministic and offline. The three real providers are checked against
RECORDED response shapes, so a change in how we read their JSON shows up here.
"""

import copy
import io
import json
import urllib.error

import pytest

import auth
import ai.agent as AG
import ai.ai_tools as T
import ai.config as C
import ai.ground as G
import ai.providers as PV
import ai.router as R
from store import STORE


# =============================================================================
# FIXTURES
# =============================================================================

@pytest.fixture(autouse=True)
def _no_ai_network(monkeypatch):
    def _refuse(*_a, **_kw):
        raise AssertionError("a test tried to reach a model provider")
    monkeypatch.setattr(PV, "_open", _refuse)
    monkeypatch.setattr(PV, "FAKE_SCRIPT", None)
    monkeypatch.setattr(PV.time, "sleep", lambda *_: None)
    STORE["ai_calls"] = {}
    yield
    STORE["ai_calls"] = {}


@pytest.fixture()
def ai_on(monkeypatch):
    for k in ("AI_MODEL_SMALL", "AI_MODEL_STRONG", "AI_DAILY_CALL_CAP", "AI_MONTHLY_USD_CAP"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AI_ENABLED", "true")
    monkeypatch.setenv("AI_PROVIDER", "fake")
    monkeypatch.setenv("AI_TIER", "paid")


def _user(slug: str) -> dict:
    auth.ensure_builtin_roles()
    name = f"ai-{slug}"
    existing = auth.find_user(name)
    if existing:
        del STORE["users"][existing["id"]]
    return auth.create_user(name, name, f"pw-{name}-12345", [f"role-{slug}"], created_by="ai-test")


def _as(client, user) -> None:
    with client.session_transaction() as s:
        s[auth.SESSION_KEY] = user["id"]


def _perms(slug: str) -> set:
    return set(auth.permissions_of(_user(slug)))


ALL = set(auth.PERMISSIONS)


# =============================================================================
# PROVIDERS — recorded shapes, normalised to one Reply
# =============================================================================

TOOLS = [{"name": "low_stock", "description": "low", "parameters": {"type": "object", "properties": {}}},
         {"name": "project_pnl", "description": "pnl",
          "parameters": {"type": "object", "properties": {"project": {"type": "string"}}}}]


def test_gemini_function_call_is_normalised_and_its_signature_kept(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = {}

    def post(url, headers, body):
        seen.update(url=url, headers=headers, body=body)
        return {"candidates": [{"content": {"role": "model", "parts": [
            {"functionCall": {"name": "project_pnl", "args": {"project": "Ganesh"}},
             "thoughtSignature": "SIG"}]}}],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 9,
                              "thoughtsTokenCount": 3}}
    monkeypatch.setattr(PV, "_post", post)
    r = PV.ask_model("sys", [{"role": "user", "text": "q"}], TOOLS, "gemini-3.1-flash-lite")
    assert r.kind == "tool" and r.tool_call["name"] == "project_pnl"
    assert r.tool_call["args"] == {"project": "Ganesh"}
    assert (r.tokens_in, r.tokens_out) == (120, 12)
    assert r.tool_call["raw"]["parts"][0]["thoughtSignature"] == "SIG"
    assert seen["headers"] == {"x-goog-api-key": "k"} and "key=" not in seen["url"]
    decls = seen["body"]["tools"][0]["functionDeclarations"]
    assert "parameters" not in decls[0], "Gemini refuses an OBJECT with no properties"
    assert decls[1]["parameters"]["properties"]["project"]

    # The raw turn is replayed verbatim on the follow-up request.
    body = PV._gemini_body("sys", [{"role": "user", "text": "q"},
                                   {"role": "assistant", "tool_call": r.tool_call},
                                   {"role": "tool", "id": "x", "name": "project_pnl", "result": {"a": 1}}],
                           None)
    assert body["contents"][1]["parts"][0]["thoughtSignature"] == "SIG"
    assert body["contents"][2]["parts"][0]["functionResponse"]["name"] == "project_pnl"


def test_gemini_text_reply_skips_thought_parts(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setattr(PV, "_post", lambda *a: {
        "candidates": [{"content": {"parts": [{"text": "thinking", "thought": True},
                                              {"text": "The answer."}]}}],
        "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2}})
    r = PV.ask_model("s", [{"role": "user", "text": "q"}], [], "m")
    assert (r.kind, r.text) == ("text", "The answer.")


def test_anthropic_tool_use_is_normalised(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    seen = {}

    def post(url, headers, body):
        seen.update(headers=headers, body=body)
        return {"content": [{"type": "text", "text": "Let me look."},
                            {"type": "tool_use", "id": "tu_1", "name": "low_stock", "input": {}}],
                "usage": {"input_tokens": 300, "output_tokens": 20}}
    monkeypatch.setattr(PV, "_post", post)
    r = PV.ask_model("sys", [{"role": "user", "text": "q"}], TOOLS, "claude-haiku-5-5")
    assert r.kind == "tool" and r.tool_call["id"] == "tu_1" and r.tool_call["args"] == {}
    assert (r.tokens_in, r.tokens_out) == (300, 20)
    assert seen["headers"]["x-api-key"] == "k"
    assert seen["body"]["tools"][1]["input_schema"]["properties"]["project"]
    body = PV._anthropic_body("sys", [{"role": "user", "text": "q"},
                                      {"role": "assistant", "tool_call": r.tool_call},
                                      {"role": "tool", "id": "tu_1", "name": "low_stock",
                                       "result": {"x": 1}}], None, "m")
    assert body["messages"][2]["content"][0]["tool_use_id"] == "tu_1"


def test_openrouter_tool_call_is_normalised(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setattr(PV, "_post", lambda *a: {
        "choices": [{"message": {"content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "project_pnl", "arguments": "{\"project\": \"Green\"}"}}]}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 7}})
    r = PV.ask_model("s", [{"role": "user", "text": "q"}], TOOLS, "some/model")
    assert r.kind == "tool" and r.tool_call["args"] == {"project": "Green"}
    assert (r.tokens_in, r.tokens_out) == (50, 7)


class _Resp:
    def __init__(self, payload):
        self._b = json.dumps(payload).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b"detail"))


def test_a_429_is_reported_busy_and_never_retried(monkeypatch):
    calls = []

    def op(req, timeout):
        calls.append(1)
        raise _http_error(429)
    monkeypatch.setattr(PV, "_open", op)
    with pytest.raises(PV.ProviderError) as e:
        PV._post("https://x", {}, {})
    assert e.value.kind == "busy" and len(calls) == 1


def test_a_server_error_is_retried_exactly_once(monkeypatch):
    calls = []

    def op(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise _http_error(503)
        return _Resp({"ok": True})
    monkeypatch.setattr(PV, "_open", op)
    assert PV._post("https://x", {}, {}) == {"ok": True} and len(calls) == 2


def test_a_refused_key_never_echoes_the_key(monkeypatch):
    monkeypatch.setattr(PV, "_open", lambda *a, **k: (_ for _ in ()).throw(_http_error(401)))
    with pytest.raises(PV.ProviderError) as e:
        PV._post("https://x", {"x-api-key": "SECRET-KEY"}, {})
    assert e.value.kind == "auth" and "SECRET" not in str(e.value)


# =============================================================================
# ROUTER
# =============================================================================

@pytest.mark.parametrize("q, domain", [
    ("Which RA bills are still outstanding?", "billing"),
    ("Kis client ka kitna baaki hai?", "billing"),
    ("profit of the Ganesh project", "projects"),
    ("Total spend per vendor", "purchasing"),
    ("Which materials are below reorder level?", "stores"),
    ("maal khatam ho raha hai kya", "stores"),
    ("Labour cost by project this month", "attendance"),
    ("November ki hajri", "attendance"),
    ("list the BOQs", "boq"),
    ("which boq is least billed", "boq"),
])
def test_keywords_route_each_area(q, domain):
    assert R.route(q) == domain


def test_a_tie_or_nothing_routes_nowhere_so_a_model_decides():
    assert R.route("PO and RA for project 2") == ""
    assert R.route("hello there") == ""


def test_a_tie_stays_in_the_last_area_but_no_keyword_asks_the_model():
    assert AG.pick_domain("PO and RA for project 2", "billing") == "billing"
    assert AG.pick_domain("low stock?", "billing") == "stores"
    assert AG.pick_domain("and for Green Valley?", "projects") == ""
    assert "previous question was about 'projects'" in R.classify_prompt("projects")
    assert "previous question" not in R.classify_prompt("")


def test_a_greeting_after_a_question_is_not_answered_with_the_last_area(client, ai_on):
    AG.answer("which bills are outstanding", {"id": "u"}, ALL)
    prev = list(STORE["ai_calls"].values())
    rec = AG.answer("hello there", {"id": "u"}, ALL, history=prev)
    assert rec["kind"] == "help" and rec["tools_called"] == []


def test_the_classifier_answer_is_parsed_strictly():
    assert R.parse_classification(" Stores. ") == "stores"
    assert R.parse_classification("none") == ""


# =============================================================================
# TOOLS — read-only, permissioned, capped
# =============================================================================

def _all_tool_calls():
    for domain, tools in T.TOOLS.items():
        for t in tools:
            yield domain, t


def test_no_tool_writes_anything(client):
    before = copy.deepcopy({k: v for k, v in STORE.items() if k != "ai_calls"})
    for domain, t in _all_tool_calls():
        T.run(domain, t.name, {}, ALL)
        T.run(domain, t.name, {"project": "a", "month": "2026-11", "boq": "BOQ"}, ALL)
    after = {k: v for k, v in STORE.items() if k != "ai_calls"}
    assert after == before


def test_every_tool_answers_with_a_headline_or_an_error(client):
    for domain, t in _all_tool_calls():
        out = T.run(domain, t.name, {}, ALL)
        assert "headline" in out or "error" in out, t.name
        json.dumps(out, default=str)


def test_a_tool_is_refused_without_its_screen_permission(client):
    out = T.run("stores", "low_stock", {}, ALL - {"stock.view"})
    assert "error" in out and "headline" not in out
    assert T.for_domain("attendance", _perms("sales-manager")) == []


def test_unknown_arguments_are_dropped_and_values_capped(client, monkeypatch):
    got = {}
    tool = T.TOOLS["stores"][1]
    monkeypatch.setitem(T.TOOLS, "stores", [tool._replace(fn=lambda perms, **kw: got.update(kw) or {})])
    T.run("stores", tool.name, {"material": "x" * 500, "evil": "1"}, ALL)
    assert set(got) == {"material"} and len(got["material"]) == 80


def test_project_pnl_withholds_labour_from_a_role_without_wages(client):
    pid, proj = next(iter(STORE["projects"].items()))
    name = proj["name"]
    no_wages = T.run("projects", "project_pnl", {"project": name}, ALL - {"attendance.view"})
    assert no_wages["rows"][0]["labour"] == "not shown to your role"
    assert "EXCLUDES labour" in no_wages["headline"]
    with_wages = T.run("projects", "project_pnl", {"project": name}, ALL)
    assert with_wages["rows"][0]["labour"].startswith("Rs ")


def test_an_ambiguous_or_unknown_project_asks_which(client):
    out = T.run("projects", "project_pnl", {"project": "zzzz-no-such"}, ALL)
    assert "error" in out and "projects" in out


def test_rows_are_capped(client, monkeypatch):
    monkeypatch.setattr(T, "MAX_ROWS", 1)
    out = T._cap([1, 2, 3])
    assert out == {"rows": [1], "total_rows": 3, "truncated": True}


def test_indian_rupees():
    assert T.rs(2169996.0) == "Rs 21,69,996"
    assert T.rs(-1234.6) == "Rs -1,235"


# =============================================================================
# GROUNDING
# =============================================================================

def test_grounding_accepts_quoted_figures_and_rejects_invented_ones():
    allowed = G.allowed_from([{"total": "Rs 21,69,996", "raw": 2169996.4, "ref": "HG/RA/26-27/0001"}])
    assert G.ungrounded("Outstanding is Rs 21,69,996 on HG/RA/26-27/0001.", allowed) == []
    assert G.ungrounded("That is about 21.7 lakh.", allowed) == ["21.7"]
    assert G.ungrounded("2 bills, 3 projects", allowed) == []


def _script(*replies):
    seq = list(replies)

    def run(system, messages, tools, model):
        return seq.pop(0)
    return run


def _tool(name, args=None):
    return PV.Reply("tool", "", {"id": "t1", "name": name, "args": args or {}, "raw": {}}, 100, 5, "fake-small")


def _text(t):
    return PV.Reply("text", t, None, 100, 20, "fake-small")


def test_an_ungrounded_answer_gets_one_rewrite(client, ai_on, monkeypatch):
    head = T.run("stores", "low_stock", {}, ALL)["headline"]
    monkeypatch.setattr(PV, "FAKE_SCRIPT", _script(
        _tool("low_stock"), _text("About 99999 items are low."), _text(head)))
    rec = AG.answer("low stock?", {"id": "u"}, ALL)
    assert rec["grounded"] is True and rec["answer"] == head and rec["model_calls"] == 3


def test_a_second_failure_shows_the_table_instead(client, ai_on, monkeypatch):
    monkeypatch.setattr(PV, "FAKE_SCRIPT", _script(
        _tool("outstanding_bills"), _text("You are owed 12345678."), _text("Still 12345678.")))
    rec = AG.answer("what is outstanding", {"id": "u"}, ALL)
    assert rec["grounded"] is False
    assert rec["answer"].startswith("Summary unavailable")
    assert "12345678" not in rec["answer"]


def test_the_loop_stops_after_three_tool_calls(client, ai_on, monkeypatch):
    calls = []

    def run(system, messages, tools, model):
        calls.append(tools)
        return _tool("low_stock") if tools else _text("Done.")
    monkeypatch.setattr(PV, "FAKE_SCRIPT", run)
    rec = AG.answer("low stock?", {"id": "u"}, ALL)
    assert len(rec["tools_called"]) == AG.MAX_TOOL_CALLS
    assert calls[-1] is None or calls[-1] == []


# =============================================================================
# GUARDS — free tier, caps, provider failure
# =============================================================================

def test_a_free_tier_is_refused_on_real_data(client, ai_on, monkeypatch):
    monkeypatch.setenv("AI_TIER", "free")
    rec = AG.answer("low stock?", {"id": "u"}, ALL, demo_data_on=False)
    assert rec["kind"] == "refused" and rec["model_calls"] == 0 and "FREE" in rec["answer"]
    rec = AG.answer("low stock?", {"id": "u"}, ALL, demo_data_on=True)
    assert rec["kind"] == "answer"


def test_the_daily_cap_refuses_without_calling_a_model(client, ai_on, monkeypatch):
    monkeypatch.setenv("AI_DAILY_CALL_CAP", "1")
    assert AG.answer("low stock?", {"id": "u"}, ALL)["kind"] == "answer"
    rec = AG.answer("low stock?", {"id": "u"}, ALL)
    assert rec["kind"] == "refused" and rec["model_calls"] == 0


def test_the_monthly_cap_refuses(client, ai_on, monkeypatch):
    monkeypatch.setenv("AI_MONTHLY_USD_CAP", "0.01")
    STORE["ai_calls"]["old"] = {"at": AG._now().strftime("%Y-%m-%d %H:%M:%S"),
                                "est_cost_usd": 0.02, "model_calls": 0}
    assert AG.answer("low stock?", {"id": "u"}, ALL)["kind"] == "refused"


def test_an_unpriced_model_is_costed_high_not_free(monkeypatch):
    import ai.pricing as PR
    monkeypatch.setenv("AI_TIER", "paid")
    cost, priced = PR.cost("some-new-model", 1_000_000, 0)
    assert priced is False and cost == PR.UNKNOWN[0]


def test_a_provider_failure_is_a_polite_answer(client, ai_on, monkeypatch):
    def boom(*a):
        raise PV.ProviderError("failed", "HTTP 400: bad")
    monkeypatch.setattr(PV, "FAKE_SCRIPT", boom)
    rec = AG.answer("low stock?", {"id": "u"}, ALL)
    assert rec["kind"] == "error" and "400" not in rec["answer"] and "400" in rec["error"]


def test_missing_key_is_reported(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert C.problems() == ["GEMINI_API_KEY is not set"]


# =============================================================================
# PAGES
# =============================================================================

def test_switched_off_says_so_and_draws_no_rail_link(client, monkeypatch):
    monkeypatch.delenv("AI_ENABLED", raising=False)
    html = client.get("/ask/").get_data(as_text=True)
    assert "switched off" in html
    assert 'href="/ask/"' not in client.get("/").get_data(as_text=True)


def test_a_director_asks_and_sees_the_answer(client, ai_on):
    _as(client, _user("director"))
    assert 'href="/ask/"' in client.get("/").get_data(as_text=True), "rail link while on"
    r = client.post("/ask/", data={"question": "Which materials are below reorder level?"})
    assert r.status_code == 302
    html = client.get("/ask/").get_data(as_text=True)
    assert "Which materials are below reorder level?" in html and "Here is what I found." in html
    assert "/ask/log" not in html, "the usage log link is the Owner's"
    assert client.get("/ask/log").status_code == 403


def test_the_owner_reads_the_log(client, ai_on):
    client.post("/ask/", data={"question": "low stock?"})
    assert "/ask/log" in client.get("/ask/").get_data(as_text=True)
    html = client.get("/ask/log").get_data(as_text=True)
    assert "low stock?" in html and "Est. spend this month" in html


@pytest.mark.parametrize("slug", ["sales-manager", "purchase-manager", "accountant", "hr",
                                  "operation-head"])
def test_other_roles_are_refused(client, ai_on, slug):
    _as(client, _user(slug))
    assert client.get("/ask/").status_code == 403


def test_answers_are_escaped(client, ai_on, monkeypatch):
    monkeypatch.setattr(PV, "FAKE_SCRIPT", _script(_text("<script>alert(1)</script> **ok**")))
    client.post("/ask/", data={"question": "low stock <b>?"})
    html = client.get("/ask/").get_data(as_text=True)
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    assert "<b>ok</b>" in html and "low stock &lt;b&gt;?" in html


def test_another_users_turn_is_never_shown(client, ai_on):
    client.post("/ask/", data={"question": "owner secret question"})
    with client.session_transaction() as s:
        ids = list(s["ai_turns"])
    _as(client, _user("director"))
    with client.session_transaction() as s:
        s["ai_turns"] = ids
    assert "owner secret question" not in client.get("/ask/").get_data(as_text=True)


def test_clear_empties_the_conversation(client, ai_on):
    client.post("/ask/", data={"question": "low stock?"})
    client.post("/ask/", data={"action": "clear"})
    assert "low stock?" not in client.get("/ask/").get_data(as_text=True)


# =============================================================================
# THE IMPORT GRAPH
# =============================================================================

def test_ai_config_is_a_leaf():
    import ast
    import pathlib
    tree = ast.parse(pathlib.Path(C.__file__).read_text(encoding="utf8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert names == {"os"}


def test_nothing_in_ai_imports_a_document_module_at_module_level():
    """The tools reach the app's modules inside function bodies only, so the
    package can never become a cycle at boot."""
    import ast
    import pathlib
    allowed = {"datetime", "collections", "json", "os", "re", "time", "uuid", "urllib",
               "store", "ai"}
    for path in pathlib.Path(C.__file__).parent.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                mods = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                mods = {(node.module or "").split(".")[0]}
            else:
                continue
            assert mods <= allowed, f"{path.name} imports {mods - allowed} at module level"


# =============================================================================
# "SET THIS UP WITH AI" ON THE BOQ IMPORT PREVIEW (ai/boq_draft.py)
# =============================================================================

import ai.boq_draft as BD
import boqimport as BI
import sheetimport as SI

# Columns: A Sr | B Particulars | C Nos | D UOM | E Rate (ambiguous) | F Amt
SHEET = [["Sr", "Particulars", "Nos", "UOM", "Rate", "Amt"],
         [1, "MS pipe 100 NB", 120, "Mtr", 850, 102000],
         [2, "Gate valve 100 NB", 6, "Nos", 7400, 44400],
         [3, "Sprinkler head 15 mm", 300, "Nos", 210, 63000]]


def _grid():
    wb = SI.from_rows([("BOQ", "visible", SHEET)])
    return wb["grid"][wb["selected"]]


GOOD = {"columns": {"A": "item_no", "B": "description", "C": "qty", "D": "unit",
                    "E": "supply_rate", "F": "supply_amount"},
        "rates_are": "selling", "markup_pct": None, "project": "", "client": "",
        "site_location": "Shed 2", "rate_basis_label": "", "notes": "", "explain": "Plain supply BOQ."}


def test_brief_sends_the_heading_and_a_few_rows_never_the_whole_sheet():
    g = _grid()
    text = BD.brief(g, SI.guess_mapping(g), "client X")
    assert "Particulars" in text and "MS pipe 100 NB" in text and "client X" in text
    big = SHEET[:1] + [[i, f"item {i}", 1, "Nos", 10, 10] for i in range(1, 400)]
    wb = SI.from_rows([("BOQ", "visible", big)])
    g2 = wb["grid"][wb["selected"]]
    assert "item 300" not in BD.brief(g2, SI.guess_mapping(g2), "")


def test_a_good_suggestion_validates_into_the_staged_shape():
    g = _grid()
    sug, probs = BD.validate(GOOD, g, "")
    assert probs == []
    assert sug["mapping"][str(g["cols"][1])] == "description"
    assert sug["rate_mode"] == "selling" and sug["prefill"] == {"site_location": "Shed 2"}


@pytest.mark.parametrize("change, needle", [
    ({"columns": {"A": "item_no", "B": "description", "D": "unit"}}, "Quantity"),
    ({"columns": dict(GOOD["columns"], E="price")}, "not an allowed target"),
    ({"columns": dict(GOOD["columns"], Z="qty")}, "no column Z"),
    ({"columns": dict(GOOD["columns"], F="qty")}, "Keep one"),
    ({"rates_are": "cost", "markup_pct": 15}, "never invent a markup"),
    ({"project": "No Such Project"}, "not in the list"),
    ({"client": "No Such Client"}, "not in the list"),
])
def test_a_bad_suggestion_is_refused_with_a_reason(client, change, needle):
    _sug, probs = BD.validate(dict(GOOD, **change), _grid(), "")
    assert any(needle in p for p in probs), probs


def test_a_cost_sheet_markup_is_taken_only_from_the_instructions(client):
    data = dict(GOOD, rates_are="cost", markup_pct=15,
                columns=dict(GOOD["columns"], E="supply_rate"))
    sug, probs = BD.validate(data, _grid(), "rates are our cost, 15% markup")
    assert probs == [] and sug["rate_mode"] == "cost" and sug["markup"] == "15"
    # A base-rate column is refused on a cost sheet: the app's own rule.
    data["columns"] = dict(GOOD["columns"], E="supply_base_rate")
    _sug, probs = BD.validate(data, _grid(), "rates are our cost, 15% markup")
    assert any("cost sheet" in p for p in probs)


def test_an_existing_project_and_client_fill_the_form_fields(client):
    pid, proj = next(iter(STORE["projects"].items()))
    company, addr = next(iter(BD._clients().items()))
    sug, probs = BD.validate(dict(GOOD, project=proj["name"], client=company), _grid(), "")
    assert probs == []
    assert sug["prefill"]["project_id"] == pid
    assert sug["prefill"]["account_name"] == company
    assert sug["prefill"]["bill_gstin"] == (addr.get("gstin") or "")


def test_the_reply_is_parsed_out_of_fences_and_chatter():
    assert BD.parse('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}
    assert BD.parse("no json here") is None


def test_a_failed_check_escalates_to_the_strong_model_once(client, ai_on, monkeypatch):
    seen = []

    def run(system, messages, tools, model):
        seen.append(model)
        bad = dict(GOOD, columns={"B": "description"})
        return _text(json.dumps(bad if len(seen) == 1 else GOOD))
    monkeypatch.setattr(PV, "FAKE_SCRIPT", run)
    out = BD.suggest(_grid(), {}, "", {"id": "u"})
    assert seen == ["fake-small", "fake-strong"]
    assert out["suggestion"] and out["grounded"] is True and out["model_calls"] == 2


def test_two_failures_keep_the_apps_own_guess(client, ai_on, monkeypatch):
    monkeypatch.setattr(PV, "FAKE_SCRIPT", lambda *a: _text("not json"))
    out = BD.suggest(_grid(), {}, "", {"id": "u"})
    assert out["suggestion"] is None and out["grounded"] is False
    assert "own column guess is kept" in out["answer"]


def _stage():
    import conftest
    wb = SI.from_rows([("BOQ", "visible", SHEET)])
    tok, _known = BI.stage(wb, "client.xlsx", conftest.ensure_test_user()["id"])
    return tok


def test_the_preview_panel_exists_only_while_ai_is_on(client, monkeypatch):
    tok = _stage()
    monkeypatch.delenv("AI_ENABLED", raising=False)
    assert "Set this up with AI" not in client.get(f"/boq/import/{tok}").get_data(as_text=True)
    monkeypatch.setenv("AI_ENABLED", "true")
    assert "Set this up with AI" in client.get(f"/boq/import/{tok}").get_data(as_text=True)


def test_set_up_with_ai_fills_the_preview_and_the_form_but_saves_nothing(client, ai_on, monkeypatch):
    pid, proj = next(iter(STORE["projects"].items()))
    monkeypatch.setattr(PV, "FAKE_SCRIPT",
                        lambda *a: _text(json.dumps(dict(GOOD, project=proj["name"]))))
    tok = _stage()
    boqs_before = len(STORE["boqs"])
    r = client.post(f"/ask/boq-import/{tok}", data={"instructions": "fire BOQ for " + proj["name"]})
    assert r.status_code == 303
    staged = STORE["boq_imports"][tok]
    assert staged["ai_prefill"]["project_id"] == pid
    assert "AI filled the columns" in client.get(f"/boq/import/{tok}").get_data(as_text=True)
    r = client.post(f"/boq/import/{tok}", data={
        **{f"map_{k}": v for k, v in staged["mapping"].items()}, "action": "confirm",
        "rate_mode": "selling"})
    assert r.status_code == 303
    form = client.get(f"/boq/import/{tok}/form").get_data(as_text=True)
    assert f'value="{pid}" selected' in form
    assert len(STORE["boqs"]) == boqs_before, "nothing is saved until Create BOQ"


def test_someone_elses_import_is_not_found(client, ai_on):
    tok = _stage()
    _as(client, _user("director"))
    assert client.post(f"/ask/boq-import/{tok}", data={"instructions": "x"}).status_code == 404
