# AI_REPORT: Ask assistant v1 (read-only Q&A), 8 December 2026

Branch `feature/ai-assistant`, cut from `demo/login-roles` at `507bd79` (the
newest demo branch: Helios Grid seed, Stores module, charts, role cards).
Nothing was deployed.

## What was built

A Director/Owner page at `/ask` that answers questions about the business data
in plain language, in English or Hinglish. **Read-only**: it writes only its
own `ai_calls` log. Off unless `AI_ENABLED=true`. The full design is in
ABOUT.md §2r.

The path of one question:

1. **Guards.** A free tier is refused unless the box is a demo
   (`QMS_DEMO_DATA=true`). The daily question cap and the monthly spend cap
   are checked before any model call.
2. **Router.** Keywords pick one of six areas: projects/P&L, billing, BOQ,
   purchasing, stores, attendance. A miss or a tie costs one small-model
   classification call.
3. **Briefing.** Only that area's one-page briefing (`ai/context/*.md`) goes to
   the model, with only that area's 2-4 read-only tools.
4. **Tools.** At most 3 tool calls. Every figure is computed in Python by the
   app's own functions. Each tool also returns a pre-built `headline` sentence.
5. **Grounding.** Every number in the answer must appear in a tool result.
   If one doesn't, the model gets one rewrite; if that fails too, the page shows
   the raw tool rows as a table with "Summary unavailable".
6. **Log.** Tokens, estimated cost, latency, whether the answer was grounded,
   and the tools called. The Owner reads this at `/ask/log`.

Providers: `gemini`, `anthropic`, `openrouter`, `fake`. You switch between them
with `AI_PROVIDER`. There is no SDK and no new dependency.

## Recon map (what the tools wrap)

| Area | Tools | App functions used | Permission per tool |
|---|---|---|---|
| projects | list_projects, project_pnl, all_projects_pnl | `pnl.figures`, `pnl.plan_of`, `pnl.current_revisions`, `attendance.labour_cost_for_project` (only with `attendance.view`) | project.view |
| billing | outstanding_bills, receivables_by_client, list_ra_bills, list_receipts | `ra.outstanding_of`, `ra.received_against`, `ra.written_off_against` | ra.view / receipt.view |
| boq | list_boqs, boq_billing_status | `pnl.plan_of`, `ra.revision_chain` (current revision only, never stacked) | boq.view |
| purchasing | list_purchase_orders, spend_by_vendor, list_product_inquiries, list_delivery_challans | STORE read (`purchases`, `purchase_orders`, `delivery_challans`) | purchase.view / po.view / dc.view |
| stores | low_stock, stock_balance, material_consumption, project_material_status | `stock.low_stock`, `stock.replay`, `stock.consumption_rows`, `stock.planned_vs_actual` | stock.view |
| attendance | labour_cost, attendance_summary | `attendance.cost_of`, `settings.ot_multiplier` | attendance.view |

Access: there are two new permissions in the group "Assistant". `ai.ask` goes to
the Director and the Owner. `ai.log` goes to the Owner ONLY, because the log
shows your cost (listed in `OWNER_ONLY_BY_DESIGN`). Each tool also checks the
screen permission it reads from, so the assistant never shows a role what that
role's screens would not.

## Files

Added:
- `ai/__init__.py`, `ai/config.py`, `ai/providers.py`, `ai/pricing.py`,
  `ai/router.py`, `ai/ai_tools.py`, `ai/ground.py`, `ai/agent.py`
- `ai/context/{projects,billing,boq,purchasing,stores,attendance}.md`
- `ask.py`, the blueprint. It sits at the top level because blueprints must be
  named after their file (`tests/test_page_reachability.py`).
- `tools/ai_eval.py`
- `tests/test_ai_assistant.py` (52 tests)
- `AI_REPORT.md`

Changed:
- `app.py`: registers `ask_bp`.
- `auth.py`: two permissions, the "Assistant" group, the Director grant and two
  registry rows.
- `store.py` and `db.py`: the `ai_calls` collection.
- `chrome.py`: the "Ask" rail entry and icon. The entry is drawn only while
  `AI_ENABLED` is on, so every page golden is byte-identical with it off.
- `.env.example`: the AI variables.
- `docs/ACCESS_MATRIX.md`: regenerated.
- ABOUT.md §2r, the module map row and the data model entry; the figures in
  CLAUDE.md, INTRODUCTION.md and PROGRESS.md (now 92 permissions and 166
  endpoints).
- Existing tests, each with its reason written beside the change:
  - `test_hardening.py`: `ai_calls` is transactional.
  - `test_nav_reachability.py`: the rail link exists only while the
    assistant is on.
  - `test_permission_reachability.py`: `ai.log` is Owner-only by design.
  - `test_registers.py`: `ask` is a new page on the register pattern.
  - `test_attendance.py`: `ai/ai_tools.py` is the second allowed importer of
    `attendance.py`, and the glob now reaches into `ai/`, so the package cannot
    get round the allowlist.

## Tests

| | passed | skipped | failed |
|---|---|---|---|
| Before (`507bd79`) | 3949 | 6 | 0 |
| After | 4001 | 6 | 0 |

No test reaches a provider: `ai.providers._open` is replaced with a refusal
around every AI test. The three real providers are checked against recorded
response shapes, including Gemini's `thoughtSignature` replay.

## Eval and cost

`python tools/ai_eval.py` builds the Helios Grid demo in memory and asks 20
questions (3 in Hinglish) as the demo Director.

**Cost was NOT measured**, because no API key was available in this session.
The run used the offline fake provider:

- Area routed correctly: **20/20**. The keyword router alone, no model.
- Tool chosen correctly: 13/20. This only measures the fake's word-overlap
  heuristic, not a real model, so ignore it.
- Grounded: 20/20.
- Prompt size: about 1,100-1,450 tokens per call (system rules plus one
  briefing). A real call adds the tool schemas and the tool's result, so expect
  roughly 2,000-4,000 input tokens per question across 2 model calls.

To get the real number, put a key in the environment and run the eval:

    AI_PROVIDER=gemini GEMINI_API_KEY=... AI_TIER=free python tools/ai_eval.py

`AI_TIER=free` is allowed here because the eval runs only on demo data. For
the paid price, use `AI_TIER=paid` with a paid key. The last line of the
output, AVG COST, is the number to price from.

## Known gaps

1. **Real-model accuracy is unmeasured.** Tool choice and argument filling
   (for example, the project name) depend on the model. Run the eval first.
2. **Prices in `ai/pricing.py`** cover only `gemini-3.1-flash-lite`, checked
   today. Any other model is costed at a deliberately high fallback rate until
   you add it.
3. **The dashboard and the project figures are not filtered per role** in the
   app itself (ABOUT.md §7 gap 27). The assistant follows the screen
   permissions, not that gap.
4. **Months given in words** ("November") rely on the model to turn them into
   YYYY-MM. The attendance briefing says to use the current year.
5. **No streaming.** The page posts and reloads, so a slow provider means a
   wait of a few seconds.
6. **Drafting documents and AI import are NOT built.** They are the next two
   passes, as planned.

## Before turning it on (existing database)

1. Grant the new permissions to the stored roles. A permission minted later
   never reaches existing roles on its own (ABOUT.md §2g):

       python tools/reconcile_role_permissions.py --only ai. --write

2. Add these to `.env`, then restart:

       AI_ENABLED=true
       AI_PROVIDER=gemini
       AI_TIER=paid
       GEMINI_API_KEY=...
       AI_MONTHLY_USD_CAP=5

## Port to the SF repo (Demo_Works, `antigravity-dev`)

- **Copy unchanged:** the `ai/` package, `ask.py` and the test file.
- **Re-apply by hand** in SF's versions of these files: the `auth.py` changes
  (permissions, group, Director grant, registry rows), `store.py`/`db.py`,
  `chrome.py` and `app.py`.
- **Function names that may differ in SF:** `pnl.figures` (SF has its own
  `pnl.py` from 2df435e onward, possibly with a different signature),
  `stock.*` (SF has no Stores module, so drop the stores area or point it at
  SF's KD inventory if that gets ported), `attendance.labour_cost_for_project`,
  and the PO status list.
- **SF wording to add to the briefings:** "PI" there means Product Inquiry;
  the SITC rate basis; billing above the BOQ quantity with a reason; and the
  receipts running account with TDS/retention.
- **SF tests:** SF has its own `test_attendance.py` allowlist and
  `OWNER_ONLY_BY_DESIGN`, so the same reasoned edits apply there.
- **Set `AI_TIER=paid` on samruddhi-prod.** The free-tier guard refuses
  otherwise, because SF's database is not a demo.


---

## Pass 2 (8 December 2026, later): "Set this up with AI" on the BOQ import

The owner's direction changed after pass 1. With SF's office staff gone, the
Director will mostly ask the AI to CREATE documents from the Excel and
requirements he shares, not ask questions. The rules he set: Haiku first,
Sonnet when the app's checks fail, test on real sheets before settling on a
model, and AI usage billed to the client as a separate monthly add-on.

**Built:**
- A "Set this up with AI" panel on `/boq/import/<token>`, shown only while
  `AI_ENABLED` is on. The operator types a line about the job, for example
  "client Prudent Teqtis, our cost, 15% markup".
- The model sees only the heading and 12 sample rows. It picks each column's
  target, decides selling or cost (it takes a markup only if the instructions
  contain a number) and fills the form's project, client, site, rate basis and
  notes.
- The app's own import checks validate the result. If they fail, the request
  goes once to Sonnet with the problems listed. If that fails too, the app
  keeps its own guess and says so.
- The preview re-renders with the suggestion; the operator confirms and the
  form opens prefilled. **No BOQ is created by the AI**; Create BOQ is still
  pressed by a person.
- **Why this is cheap and robust:** the lines themselves are still parsed
  deterministically by `sheetimport.build()`, so a 500-line sheet costs the
  same as a 20-line one. The brief for `demo_files/sample_boq.xlsx` is about
  650 tokens, plus about 450 for the instructions. That is roughly 1,100 in
  and 200 out per attempt, or about $0.0002 on Haiku and $0.004 on Sonnet
  (estimates).

**Tests:** 4018 passed, 6 skipped, 0 failed (17 new).

**To compare models on SF's real sheets** (on your machine, a PAID key only;
the tool refuses a free tier):

    AI_PROVIDER=anthropic AI_TIER=paid ANTHROPIC_API_KEY=... python tools/ai_eval.py --boq Jamnagar.xlsx IronMountain.xlsx WO.xlsx --models claude-haiku-5-5,claude-sonnet-5-5 --instructions "..."

It prints each model's column choices next to the app's own guess, PASS or
FAIL against the app's checks, and the tokens and cost per sheet.

**Port note for SF:** SF's importer has more targets than Sample's (discount,
SITC rate basis). `validate()` reads `SI.TARGETS` and the app's own
problem functions, so it adapts to them. The system prompt's rule about rate
columns needs one line for SITC.

**Next, in the owner's order:** PO / Product Inquiry, then DC, then
Quotation / PI / RA, then PDF import.
