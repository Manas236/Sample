"""
tools/ai_eval.py — 20 questions against the Helios Grid demo, and what they cost.

    python tools/ai_eval.py                   # the provider in the environment, or fake
    python tools/ai_eval.py --fake            # offline: routing and tool choice only
    python tools/ai_eval.py --json out.json   # also write every row

    # BOQ import set-up, on REAL client sheets (paid tier only):
    python tools/ai_eval.py --boq a.xlsx b.xlsx --models claude-haiku-5-5,claude-sonnet-5-5
    python tools/ai_eval.py --boq a.xlsx --instructions "client Prudent Teqtis, our cost, 15% markup"

It builds the solar demo IN MEMORY (DB_ENABLED=false, QMS_DEMO_DATA=true for
this process only — nothing touches a database), signs in as the demo
Director, and asks each question through `ai.agent.answer()`, the same path
/ask uses. For each one it records the area the router chose against the
expected one, the tools called, whether every figure was grounded, tokens and
the estimated cost.

The summary line is the number to price from: AVERAGE COST PER QUESTION.

⚠ A real run sends the DEMO data to the provider. That is what demo data is
  for; never point this at a real client's database. With AI_TIER=free the
  agent allows it only because this process is a demo (QMS_DEMO_DATA=true).
"""

import argparse
import json
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# (question, expected area, a tool that should be among those called)
QUESTIONS = [
    ("Which RA bills are still outstanding?", "billing", "outstanding_bills"),
    ("How much does each client owe us?", "billing", "receivables_by_client"),
    ("List all RA bills that are still in draft", "billing", "list_ra_bills"),
    ("What payments did we receive in September 2026?", "billing", "list_receipts"),
    ("Show me the profit and loss of every project", "projects", "all_projects_pnl"),
    ("What is the actual margin on the Shree Ganesh Polymers project?", "projects", "project_pnl"),
    ("List all our projects", "projects", "list_projects"),
    ("Which project is making the most profit?", "projects", "all_projects_pnl"),
    ("List the current BOQs and their value", "boq", "list_boqs"),
    ("How much of BOQ HG/BOQ/26-27/0002 is still unbilled?", "boq", "boq_billing_status"),
    ("Total spend per vendor", "purchasing", "spend_by_vendor"),
    ("List the purchase orders for SunPeak", "purchasing", "list_purchase_orders"),
    ("Which delivery challans went out?", "purchasing", "list_delivery_challans"),
    ("Which materials are below reorder level?", "stores", "low_stock"),
    ("How much stock of modules do we have?", "stores", "stock_balance"),
    ("What material was consumed at the Ganesh site?", "stores", "material_consumption"),
    ("Labour cost by project for 2026-11", "attendance", "labour_cost"),
    ("Kis client ka kitna paisa baaki hai?", "billing", "receivables_by_client"),
    ("maal khatam ho raha hai kya? reorder list dikhao", "stores", "low_stock"),
    ("November 2026 ki hajri ka summary do", "attendance", "attendance_summary"),
]


def build_demo():
    import dotenv
    dotenv.load_dotenv = lambda *a, **k: False      # never read a real .env here
    dotenv.main.load_dotenv = lambda *a, **k: False
    os.environ["DB_ENABLED"] = "false"
    os.environ["QMS_DEMO_DATA"] = "true"
    os.environ.setdefault("SECRET_KEY", "ai-eval")
    import app as A
    import auth
    import material_seed as MS
    import solar_seed as SS
    from store import STORE
    auth.ensure_builtin_roles()
    SS.create_users(auth)

    def client_as(user):
        A.app.config["TESTING"] = False
        c = A.app.test_client()
        with c.session_transaction() as s:
            s[auth.SESSION_KEY] = user["id"]
        return c
    owner = auth.find_user(SS.USERS[0][0])
    SS.build(client_as(owner), STORE)
    MS.build(client_as(owner), STORE, auth)
    return auth, auth.find_user("director")


def boq_eval(files, models, instructions) -> int:
    """
    "Set this up with AI" on each workbook, once per model, with NO escalation
    (strong = small), so each model is measured on its own. Prints the column
    choices next to the app's own guess, whether the result passed the app's
    checks, tokens and cost. The lines are never sent; see ai/boq_draft.py.
    """
    import ai.config as C
    if C.tier() == "free" or C.provider() in ("", "fake"):
        print("REFUSED: --boq reads REAL client sheets. Use a PAID key (AI_TIER=paid) "
              "with AI_PROVIDER=anthropic or gemini. Free tiers may train on what they get.")
        return 2
    build_demo()
    import ai.boq_draft as BD
    import sheetimport as SI
    print(f"Provider {C.provider()} · tier {C.tier()}\n")
    total = {}
    for path in files:
        data = pathlib.Path(path).read_bytes()
        wb = SI.read(data, pathlib.Path(path).name)
        grid = wb["grid"][wb["selected"]]
        guess = SI.guess_mapping(grid)
        print(f"=== {path} (sheet: {wb['sheets'][wb['selected']].get('name')})")
        letters = [SI.col_letter(c) for c in grid["cols"]]
        print("    app guess : " + ", ".join(f"{l}={guess.get(str(c)) or '-'}"
                                             for l, c in zip(letters, grid["cols"])))
        for model in models:
            os.environ["AI_MODEL_SMALL"] = model
            os.environ["AI_MODEL_STRONG"] = model
            out = BD.suggest(grid, guess, instructions, {"id": "eval"}, demo_data_on=False)
            sug = out.get("suggestion")
            cols = (", ".join(f"{l}={sug['mapping'].get(str(c)) or '-'}"
                              for l, c in zip(letters, grid["cols"])) if sug else "(none)")
            print(f"    {model:20s}: {'PASS' if sug else 'FAIL'}  {out['tokens_in']}/{out['tokens_out']} tok"
                  f"  ${out['est_cost_usd']:.5f}  calls={out['model_calls']}")
            print(f"        columns: {cols}")
            if sug:
                print(f"        rates: {sug['rate_mode']} {sug['markup'] or ''}  prefill: {sug['prefill']}")
            print(f"        note: {out['answer'][:200]}")
            t = total.setdefault(model, [0, 0.0, 0])
            t[0] += 1 if sug else 0
            t[1] += out["est_cost_usd"]
            t[2] += 1
        print()
    for model, (ok, cost, n) in total.items():
        print(f"{model:20s} passed {ok}/{n}  avg ${cost / n:.5f} per sheet")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--fake", action="store_true", help="use the offline fake provider")
    ap.add_argument("--json", help="write every row to this file")
    ap.add_argument("--boq", nargs="+", help="Excel BOQs to run 'Set this up with AI' on")
    ap.add_argument("--models", default="", help="comma-separated models to compare (--boq)")
    ap.add_argument("--instructions", default="", help="what the operator would type (--boq)")
    args = ap.parse_args(argv)
    if args.boq:
        os.environ["AI_ENABLED"] = "true"
        os.environ.setdefault("AI_DAILY_CALL_CAP", "1000")
        os.environ.setdefault("AI_MONTHLY_USD_CAP", "100")
        import ai.config as C
        models = [m.strip() for m in args.models.split(",") if m.strip()] or [C.model_small()]
        return boq_eval(args.boq, models, args.instructions)

    os.environ["AI_ENABLED"] = "true"
    import ai.config as C
    if args.fake or C.problems():
        if not args.fake:
            print("No usable provider configured (" + "; ".join(C.problems())
                  + "). Running with the FAKE provider: cost NOT measured.")
        os.environ["AI_PROVIDER"] = "fake"
        os.environ.pop("AI_MODEL_SMALL", None)
        os.environ.pop("AI_MODEL_STRONG", None)
    os.environ.setdefault("AI_DAILY_CALL_CAP", "1000")
    os.environ.setdefault("AI_MONTHLY_USD_CAP", "100")

    auth, director = build_demo()
    import ai.agent as AG
    perms = set(auth.permissions_of(director))
    measured = C.provider() != "fake"
    print(f"Provider {C.provider()} · model {C.model_small()} · tier {C.tier()} · "
          f"{'MEASURED' if measured else 'NOT MEASURED (fake)'}\n")

    rows = []
    for q, area, tool in QUESTIONS:
        with __import__("app").app.test_request_context():
            rec = AG.answer(q, director, perms, demo_data_on=True)
        ok_area = rec["domain"] == area
        ok_tool = tool in rec["tools_called"]
        rows.append({"question": q, "expected_area": area, "area": rec["domain"],
                     "expected_tool": tool, "tools": rec["tools_called"],
                     "area_ok": ok_area, "tool_ok": ok_tool, "grounded": rec["grounded"],
                     "kind": rec["kind"], "tokens_in": rec["tokens_in"],
                     "tokens_out": rec["tokens_out"], "cost_usd": rec["est_cost_usd"],
                     "priced": rec["priced"], "latency_ms": rec["latency_ms"],
                     "answer": rec["answer"], "error": rec["error"]})
        mark = "ok " if ok_area and ok_tool else "MISS"
        print(f"[{mark}] {q[:60]:60s} {rec['domain'] or '-':10s} "
              f"{','.join(rec['tools_called']) or '-':28s} grounded={rec['grounded']} "
              f"{rec['tokens_in']}/{rec['tokens_out']} ${rec['est_cost_usd']:.5f}")

    n = len(rows)
    paid = [r for r in rows if r["tokens_in"]]
    avg_in = sum(r["tokens_in"] for r in paid) / max(len(paid), 1)
    avg_out = sum(r["tokens_out"] for r in paid) / max(len(paid), 1)
    avg_cost = sum(r["cost_usd"] for r in rows) / n
    print()
    print(f"Area correct   {sum(r['area_ok'] for r in rows)}/{n}")
    print(f"Tool correct   {sum(r['tool_ok'] for r in rows)}/{n}")
    print(f"Grounded       {sum(1 for r in rows if r['grounded'])}/{n}  "
          f"(table fallback: {sum(1 for r in rows if r['grounded'] is False)})")
    print(f"Avg tokens     {avg_in:.0f} in / {avg_out:.0f} out per question")
    if measured:
        print(f"AVG COST       ${avg_cost:.5f} per question "
              f"(${avg_cost * 900:.2f} for 30 questions a day for a month)")
        if any(r["priced"] is False for r in rows):
            print("               ⚠ model missing from ai/pricing.py: costed at the HIGH fallback rate")
    else:
        print("AVG COST       not measured (fake provider, no key)")
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(rows, indent=2, ensure_ascii=False),
                                           encoding="utf8")
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
