"""
ai/boq_draft.py — "Set this up with AI" on the BOQ import preview (8 December 2026).

The operator uploads the client's Excel as always (`boqimport.py`), types a
line or two about the job ("BOQ for the Jamnagar shed, client Prudent Teqtis,
rates are our cost, 15% markup"), and the model fills in what the preview
otherwise asks a person to decide:

    * which column holds what            (the same targets as the dropdowns)
    * selling rates or our cost, and the markup  — ONLY if the words say so
    * the form's heading fields          project, client, site, rate basis, notes

⚠ **What the model never does: read every line.** The lines, sections, totals
  and flags still come from `sheetimport.build()`, deterministically, exactly
  as for a manual import. The model sees the heading row and a dozen sample
  rows. That is why a small model can do this well and why it costs a few
  thousand tokens whatever the sheet's length.

⚠ **Nothing is saved.** The suggestion is written onto the STAGED import
  (`boq_imports`), the preview re-renders with it, and the operator still
  confirms; the BOQ is created only by Create BOQ on the ordinary form.

Checks, then escalation (the owner's rule, 8 December 2026: Haiku first,
Sonnet when the checks fail):

    small model ─► parse + validate ─ ok ─► apply
                         │ problems
                         ▼
    strong model, told the problems ─► parse + validate ─ ok ─► apply
                                              │ still wrong
                                              ▼
                       keep the app's own guess; say so on the page

Validation is the app's OWN rules — `sheetimport.mapping_problems()` and
`boqimport.mode_problems()` — plus: a project or client must be one that
EXISTS (by exact name), and a markup is never accepted unless the
instructions contain a number.
"""

import json
import re
import time
import uuid

import ai.agent as AG
import ai.config as C
import ai.providers as PV

SAMPLE_ROWS = 12
CELL_CHARS = 50
MAX_INSTRUCTIONS = 1000

SYSTEM = """You set up the import of a client's Excel bill of quantities (BOQ) into a contractor's software.
You get: the sheet's columns (letter, heading, sample values), the software's current guess,
the allowed targets, the user's instructions, and the existing projects and clients.

Reply with ONLY one JSON object, nothing before or after it:
{"columns": {"A": "<target>", "B": "<target>", ...},
 "rates_are": "selling" or "cost",
 "markup_pct": number or null,
 "project": "<an existing project name, exactly as listed, or empty>",
 "client": "<an existing client name, exactly as listed, or empty>",
 "site_location": "<short text or empty>",
 "rate_basis_label": "<short text or empty>",
 "notes": "<short text or empty>",
 "explain": "<one short sentence on what you decided>"}

Rules:
- Give EVERY column letter a target. Use "" to ignore a column.
- Each target at most once. "description" and "qty" are required.
- An amount column is only ever a check-only target (supply_amount, install_amount, amount).
- A rate column must say supply or installation. If the heading does not say and the
  instructions do not say, a single rate column is supply_rate.
- "cost" ONLY when the instructions or the headings say the rates are our own cost or buying
  price. Then markup_pct must come from the instructions; never invent a markup.
- Never invent a project or client. If the instructions name one that is not listed, leave it empty
  and say so in notes.
"""


def _letter(c) -> str:
    import sheetimport as SI
    return SI.col_letter(int(c))


def _cell(v) -> str:
    s = "" if v is None else str(v).replace("\n", " ").strip()
    return s[:CELL_CHARS] + ("..." if len(s) > CELL_CHARS else "")


def _projects() -> list:
    from store import STORE
    return sorted({str(p.get("name") or "").strip() for p in (STORE.get("projects") or {}).values()
                   if str(p.get("name") or "").strip()})


def _clients() -> dict:
    """{company: address record}, billing addresses preferred."""
    from store import STORE
    out = {}
    for a in (STORE.get("addresses") or {}).values():
        name = str(a.get("company") or "").strip()
        if not name:
            continue
        if name not in out or a.get("type") == "billing":
            out[name] = a
    return out


def brief(grid: dict, mapping: dict, instructions: str) -> str:
    """Everything the model sees, as plain text. A dozen rows, never the sheet."""
    import sheetimport as SI
    labels = SI.header_labels(grid)
    cols = grid["cols"]
    lines = ["COLUMNS (letter | heading | current guess):"]
    for ci, c in enumerate(cols):
        guess = mapping.get(str(c), "")
        lines.append(f"{_letter(c)} | {labels.get(ci, '').strip() or '(no heading)'} | {guess or 'ignore'}")
    start = SI.data_start(grid)
    lines.append("\nSAMPLE ROWS (excel row: letter=value):")
    for rnum, vals in grid["rows"][start:start + SAMPLE_ROWS]:
        cells = [f"{_letter(c)}={_cell(vals[ci])}" for ci, c in enumerate(cols)
                 if ci < len(vals) and vals[ci] not in (None, "")]
        lines.append(f"row {rnum}: " + "; ".join(cells))
    lines.append("\nALLOWED TARGETS: " + ", ".join(
        f'"{k}" ({l})' for k, l in SI.TARGETS if k))
    words = SI.cost_words(grid)
    if words:
        lines.append("HEADING WORDS SUGGESTING COST: " + ", ".join(w for w, _cell_ in words))
    lines.append("\nEXISTING PROJECTS: " + ("; ".join(_projects()[:60]) or "(none)"))
    lines.append("EXISTING CLIENTS: " + ("; ".join(sorted(_clients())[:80]) or "(none)"))
    lines.append("\nUSER INSTRUCTIONS:\n" + (instructions.strip() or "(none given)"))
    return "\n".join(lines)


def parse(text: str):
    """The first {...} object in the reply, or None."""
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        out = json.loads(t[i:j + 1])
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def validate(data, grid: dict, instructions: str) -> tuple:
    """
    `(suggestion, problems)`. The suggestion is in the staged import's own
    shape — mapping keyed by column index string, rate_mode, markup, prefill.
    """
    import boqimport as BI
    import sheetimport as SI
    if data is None:
        return None, ["The reply was not one JSON object."]
    probs = []
    by_letter = {_letter(c): str(c) for c in grid["cols"]}
    raw = data.get("columns") if isinstance(data.get("columns"), dict) else {}
    posted = {}
    for letter, target in raw.items():
        key = by_letter.get(str(letter).strip().upper())
        if key is None:
            probs.append(f"There is no column {letter}.")
            continue
        target = "" if target in (None, "ignore") else str(target)
        if target not in SI.TARGET_KEYS:
            probs.append(f"Column {letter}: {target!r} is not an allowed target.")
            continue
        posted[key] = target
    mapping = SI.clean_mapping(grid, posted)
    probs += SI.mapping_problems(grid, mapping)

    mode = data.get("rates_are") if data.get("rates_are") in BI.RATE_MODES else "selling"
    markup = ""
    if mode == "cost":
        m = data.get("markup_pct")
        if m in (None, ""):
            probs.append("rates_are is cost but markup_pct is missing.")
        elif not re.search(r"\d", instructions or ""):
            probs.append("A markup was given but the instructions contain no number; "
                         "never invent a markup.")
        else:
            markup = str(m)
        probs += BI.mode_problems(mode, markup, mapping)

    prefill = {}
    project = str(data.get("project") or "").strip()
    if project:
        from store import STORE
        hit = [pid for pid, p in (STORE.get("projects") or {}).items()
               if str(p.get("name") or "").strip() == project]
        if hit:
            prefill["project_id"] = hit[0]
            prefill["project_name"] = project
        else:
            probs.append(f"Project {project!r} is not in the list. Use an exact name or empty.")
    client = str(data.get("client") or "").strip()
    if client:
        addr = _clients().get(client)
        if addr:
            prefill.update({"account_name": client,
                            "contact_person": addr.get("contact_name") or "",
                            "bill_city": addr.get("city") or "",
                            "bill_state": addr.get("state") or "",
                            "bill_gstin": addr.get("gstin") or ""})
        else:
            probs.append(f"Client {client!r} is not in the list. Use an exact name or empty.")
    for k, cap in (("site_location", 120), ("rate_basis_label", 80), ("notes", 400)):
        v = str(data.get(k) or "").strip()
        if v:
            prefill[k] = v[:cap]
    return ({"mapping": mapping, "rate_mode": mode, "markup": markup, "prefill": prefill,
             "explain": str(data.get("explain") or "")[:300]}, probs)


def suggest(grid: dict, mapping: dict, instructions: str, user: dict,
            demo_data_on: bool = False) -> dict:
    """
    Ask, check, escalate once. Returns the `ai_calls` row it wrote, with
    `suggestion` set when a valid one was found (else None).
    """
    started = time.monotonic()
    instructions = (instructions or "").strip()[:MAX_INSTRUCTIONS]
    meter = AG._Meter()
    rec = {"id": str(uuid.uuid4()), "at": AG._now().strftime("%Y-%m-%d %H:%M:%S"),
           "user_id": user.get("id"), "user_name": user.get("display_name") or user.get("username"),
           "provider": C.provider(), "question": "BOQ import: " + (instructions or "(no instructions)"),
           "answer": "", "fallback_rows": [], "domain": "boq_import", "tools_called": [],
           "grounded": None, "kind": "draft", "error": "", "suggestion": None}

    def finish(kind, text, error=""):
        rec.update({"kind": kind, "answer": text, "error": error,
                    "model": ", ".join(meter.models), "model_calls": meter.calls,
                    "tokens_in": meter.t_in, "tokens_out": meter.t_out,
                    "est_cost_usd": round(meter.cost, 6), "priced": meter.priced,
                    "latency_ms": int((time.monotonic() - started) * 1000)})
        AG.log()[rec["id"]] = rec
        return rec

    refusal = C.free_tier_refusal(demo_data_on) or "; ".join(C.problems()) or AG.cap_refusal()
    if refusal:
        return finish("refused", refusal)

    msgs = [{"role": "user", "text": brief(grid, mapping, instructions)}]
    try:
        reply = PV.ask_model(SYSTEM, msgs, None, C.model_small())
        meter.add(reply)
        sug, probs = validate(parse(reply.text), grid, instructions)
        if probs:
            msgs += [{"role": "assistant", "text": reply.text},
                     {"role": "user", "text": "That reply has these problems:\n- " + "\n- ".join(probs)
                      + "\nReply again with the corrected JSON object only."}]
            reply = PV.ask_model(SYSTEM, msgs, None, C.model_strong())
            meter.add(reply)
            sug, probs = validate(parse(reply.text), grid, instructions)
        if probs:
            rec["grounded"] = False
            return finish("draft", "The AI's suggestion did not pass the checks, so the "
                          "app's own column guess is kept: " + "; ".join(probs[:3]))
        rec["grounded"] = True
        rec["suggestion"] = sug
        return finish("draft", sug["explain"] or "Columns and heading fields filled in.")
    except PV.ProviderError as e:
        msg = str(e) if e.kind == "busy" else "The assistant could not reach the model right now."
        return finish("error", msg, f"{e.kind}: {e}")
