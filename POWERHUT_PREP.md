# Powerhut demo prep — `demo/powerhut-prep` (4 December 2026)

Branch `demo/powerhut-prep`, cut from `demo/solar-epc` @ `1d7017c`. Nothing was
deployed and no other branch was touched.

**Tests (Linux, CPython 3.13, pytest 9.1.1, `python -m pytest -q -p no:cacheprovider`):**

| | Passed | Skipped | Failed |
|---|---|---|---|
| Baseline, `demo/solar-epc` @ `1d7017c` | 3,729 | 6 | 0 |
| This branch | 3,765 | 4 | 0 |

No test failed before the work started, so there are no inherited failures. The
skip count dropped by 2 only because a local `.env` existed for the second run
(`test_env_isolation.py` skips both tests when there is none). **Every print
golden (`tests/test_print_golden.py`) passes unchanged.** Three page goldens
were re-baselined, each in its `main` block only and each with a `# was` line:
the project page (P&L number format), the charges ledger (overflow) and
settings (the new Client Branding section).

**Live check (local MySQL 8 seeded with `tools/seed_demo.py --reset`, Playwright Chromium):**
every link reachable for each of the 7 roles was followed in three
passes: baseline, toggle OFF, and toggle ON with "Test Renewables" and a
generated logo. That is about 980 page loads per pass at 1366×768, with key
screens also captured at 1920×1080. **0 × 500 in every pass.** Every
non-200 is a 403 from a role following a link it may not use (see item 6). All 253 owner pages, prints included, were also dumped OFF → ON → OFF:
**252 of 253 were byte-identical** before and after. The one that differed is `/boq/create?demo=1`, and only by the
random line IDs that form mints on every render.

---

## a. Ranked issues — BLOCKERS first, then OPTIONAL

**BLOCKERS (could embarrass you live)**

1. **The box still has the old seed data until you reseed it.** Three of the
   fixes below are in the seed (the pipeline, the challan numbers, and the
   margin note on the BOQ print). They only reach a database through
   `tools/seed_demo.py --reset`, and that run **wipes anything you added on the
   box by hand** (it takes a dated backup first). Without a reseed:
   - the dashboard shows one stage, ₹0 won and no win rate;
   - challans and the RA bills that cite them read `HG/DC//0001`;
   - **the printed BOQ rev 1 says "module margin 8% → 6%" to the customer.**
   See section e, step 7.
2. **With Client branding ON, printed documents still carry Helios Grid's
   statutory details**, as the brief specified (name and logo only). That
   means the legal name "Helios Grid Energy Pvt Ltd" under the name, the
   address, GSTIN, PAN, phone, `projects@heliosgrid.example`, the website, the
   bank A/C name, the foot strip, the tagline "Rooftop & Industrial Solar EPC ·
   demo data" and the `HG/` document prefix. On screens only the footer
   contact line and the sign-in page show them.
   **For the demo, either keep printed documents on Helios (toggle OFF), or
   change those fields on /settings before you present and change them back
   afterwards.** No fields were added for them, as you asked.
3. **The public page `/welcome/`, with branding ON,** shows the client name in
   its header, but its paragraphs are free text typed in Settings and still say
   "Helios Grid Energy designs…". Don't open `/welcome/` with branding ON.

**OPTIONAL (worth knowing; avoid on the day)**

4. Money formats are mixed on screens. The dashboard, RA bill view, project
   P&L and every print use lakh/crore (`1,03,89,297`). The registers
   (quotations, BOQs, RA, POs, receipts, invoices) use thousands
   (`10,042,988`): that is the product's documented screen convention
   (ABOUT.md §9). Changing it touches ~60 sites in 12 modules, including
   frozen `quotation.py` and the billing chain, so it was not changed.
5. The RA tax-invoice print adds up the **Claim Qty column across mixed units**
   on the Grand Total row (`3712` = Nos + Mtr + Set), at `ra.py:5028`
   (`DS.total_row("Grand Total (inclusive of taxes)", …)`). It is a print-template value in the
   billing chain, so it was left. The fix: print a blank cell there instead of
   the sum.
6. Non-Owner roles see buttons that answer 403. For example, Sales sees
   "+ RA" and "Purchase Order from BOQ" on a BOQ page, and Accounts sees
   "Edit" on a PO. That is around 10–44 dead links per role. **Demo as `owner`
   only.** The fix is per-page `can_reach()` guards in boq.py, ra.py,
   purchase.py and receipt.py, which is a multi-module change.
7. The Project 1 page is **~20,000 px tall** because its "Site Labour" panel
   lists all 270 attendance markings. Stop scrolling after the P&L and the RA
   bills panel. The fix: collapse that panel in `projectview.py` behind a
   `<details>`.
8. **Create BOQ → "Load demo"** (`/boq/create?demo=1`) fills a *civil /
   plumbing* sample (brick masonry, CPVC, WCs), not a solar one. Don't click
   it. It is the product's built-in demo (ABOUT.md §5 `/boq` "Loading the demo
   into the form").
9. Proforma Invoices and Tax Invoices read **0**: in this flow the RA bills
   carry the tax invoices. Don't open those two registers.
10. Seed-time timestamps: RA bills show "Issued on" and quotations show stage
    history at the time the seed ran, which is later than the documents' own
    dates. The times are in UTC unless the box's timezone is IST (DEPLOY.md
    §9.1a).
11. Charge attachments show "0.0 MB" because the demo PDFs are tiny.
12. The quotation view's PO-value placeholder uses thousands grouping
    (`2,597,648`). It is in frozen `quotation.py`, so it was left.

## b. What was fixed (one commit each)

- `75c80e8` Seed: a sales pipeline with a deal at every stage (Technical, Commercial, Negotiation, PO Expected, Lost), and Project 1's offer marked **Won** with its PO. 5 fictional Maharashtra leads, added through the app's own routes.
- `6435bf7` Seed: challan numbers print `HG/DC/0001`, not `HG/DC//0001`.
- `ec6f5f9` Seed: the BOQ rev 1 note no longer prints "module margin 8% → 6%" on the customer's copy.
- `3a51c2d` Employee form: the browser tab no longer shows a literal `<span>`.
- `f8ed62c` Project P&L: money in lakh/crore grouping (`₹ 1,03,89,297`, not `₹ 10,389,297`).
- `adb170d` Charges ledger: the table scrolls inside its card instead of clipping Edit/Delete off the page.
- `850d479` **Client branding** (Part 2), below.

### Part 2 — Client branding

- **Existing branding (kept as the default):** the name and logo are
  `/settings` values (`STORE["settings"]["company"]`, `["logo"]`) that
  `branding.apply_settings()` / `apply_logo()` push onto module globals read at
  render time. There is no config file or env var for them.
- **New:** `/settings/branding` is reached from a "Client Branding" section at
  the top of /settings. It holds the **Use client branding** switch, a
  **Company name** (required to switch on, whitespace collapsed, ≤ 60) and a
  **logo** (PNG/JPEG/WebP/SVG, ≤ 2 MB).
- **Admin only** = the `settings.edit` permission: Owner and Director, the
  app's admin tier. Every other role gets **403 on GET and POST** from the
  central gate.
- **Storage:** its own settings row, `client_branding`. There is no new table
  and no migration: the app persists settings rows automatically, and an
  existing database without the row is OFF, so it is safe and idempotent on the
  demo DB. **The company and logo config is never written**, and the
  /settings form keeps showing the configured name and logo while it is ON.
- **ON:** the name and logo change in the nav, the sign-in page, every tab
  title, the dashboard, footers, the public page header and every printed
  letterhead (the same slot; a raster is fitted, not cropped, so the aspect
  ratio holds). The "For …" signature line on all nine document types changes
  too. A document's stored branch is swapped only when it equals the
  configured company name. It takes effect on the next page load, with no
  restart. **ON with no logo shows the name and no logo** (a monogram tab
  icon), never Helios's.
- **OFF:** the code path that existed before runs. No print golden moved, and
  the test suite turns it ON then OFF through the route and re-runs the print
  goldens.
- **Upload safety:** the extension and the sniffed content must agree. Rasters
  are decoded and re-encoded to PNG with metadata stripped (the existing
  `logo.encode()`). SVG is parsed with `defusedxml` (no DTD or entities) and
  **refused** if it contains `<script>`, `<foreignObject>`, animation,
  `on*` handlers, `javascript:`, or any external href / `url()`. What passes is
  re-serialised. **Cache-busting:** logos are inline data URIs (the app has no
  `/static`), so a new upload is in the very next page and there is no URL for
  a browser to cache.
- **Emails:** the app sends none.
- **Tests:** `tests/test_client_branding.py` (28 tests) covers admin-only GET
  and POST for all 7 roles, ON rendering (dashboard, login, landing, four print
  documents' letterhead and signature), no-logo ON, SVG accepted and cleaned,
  instant switching, name rules, 11 bad files, the oversize file, and the print
  goldens after ON → OFF.

## c. Found but deliberately left alone

- Items 4, 5, 6, 7, 8 and 12 above are each a multi-module, billing-chain,
  frozen-file or print-layout change. The file and the fix are given with each
  item.
- The "Designed & developed by Manas Gawde" credit on `/welcome/` is your own
  credit and is pinned by `tests/test_landing.py`. It was kept.
- Code comments that mention hydrant/sprinkler (in `sheetimport.py` and
  `purchase.py`) describe generic workbook shapes and never render.
  **No original-client name, fire-safety UI text, client names, GSTINs, phones or
  e-mails were found in any rendered page** (all 253 owner pages scanned; every
  e-mail is `*.example`, and every GSTIN uses a zero serial).
- **ABOUT.md (782 KB, 12,000 lines) was not read end to end**, despite
  CLAUDE.md asking for it. Only the sections for the code touched were read
  (§9, `/settings`, the P&L and charge rules).

## d. Click-path for Powerhut (6–8 steps, as `owner`)

1. **Sign in** as `owner`, then open the **Dashboard**: ₹2.33 Cr open pipeline
   across six stages, a 50% win rate, a "Needs attention" item (Vasundhara —
   PO awaited) and the monthly quoted-value chart.
2. **Quotations → Won tab → QT-0001** (Shree Ganesh Polymers): the deal panel
   shows the customer PO and stage history, and below it the printed offer.
   Click **Print**.
3. **Projects → Shree Ganesh Polymers — 350 kWp Rooftop**: the **Profit &
   Loss** panel shows contract ₹1,03,89,297, 98.3% billed, planned vs actual
   margin, and still owed. Stay above "Site Labour".
4. From the project, open **BOQ HG/BOQ/26-27/0002 → Print**: the price-summary
   cover with solar terms (net metering, DISCOM, module warranty), then the
   five-section BOQ (modules & inverters, structure, BOS, I&C, liaisoning).
5. **Running Account Bills → RA2**: the above-BOQ cable claim with its reason
   (4,450 m vs 4,200 m), previous / this / balance quantities, and the receipt
   and carried-forward balance. Then **Print / Tax Invoice**: 5% and 18% GST
   slabs, CGST/SGST and the amount in words.
6. **RA3 (installation)**: billed against the **joint measurement sheet**, with
   ₹12,60,236 previous balance carried in.
7. **Purchase Orders → HG/PO/26-27/0001** (modules from SunPeak, converted
   from the lowest of two Product Inquiries), then **HG/PO/26-27/0005**, the
   installation work order. This is the buy side, priced at cost.
8. *(Optional finale)* **Settings → Client branding**: switch on with
   "Powerhut Renewable" and their logo, then go back to the Dashboard. **Turn it
   off before printing anything** (blocker 2).

Avoid: non-Owner logins, Proforma/Tax Invoice registers, "Load demo" on Create
BOQ, scrolling the project page past the RA panel, and `/welcome/` with
branding ON.

## e. Deploy to `sample-demo` (Lightsail)

⚠ **I could not determine the box's app path, service name, service user, or
whether it runs gunicorn under systemd or `python app.py`.** The repo has no
record of the demo box: DEPLOY.md documents a generic Ubuntu install with
placeholders (`/opt/<app>/app`, `<service>`, `<app-user>`). So step 1 finds
them, and steps 2–9 use the values you set in step 2. Nothing below is a
guessed path. Every command is one line. `sudo` is passwordless on the default
Lightsail `ubuntu` user.

There is **no migration**: the new settings row is created the first time you
save /settings/branding. There are **no new packages**: `defusedxml` is
already in `requirements.txt` and installed.

1. Find the service and its folder (read the output; nothing changes):
   `systemctl list-units --type=service --all | grep -i -E 'qms|gunicorn|flask|sample'`
   then `systemctl cat <the-service-you-found> | grep -E 'WorkingDirectory|ExecStart|User'`
   (if nothing matches: `ps aux | grep -E 'gunicorn|app.py' | grep -v grep`)
2. Set the three values for this shell, from step 1:
   `APP=/the/WorkingDirectory/from/step1; SVC=the-service-name; U=the-User-from-step1`
3. Record the commit that is live now (this is your rollback point):
   `sudo -u "$U" git -C "$APP" rev-parse HEAD | tee ~/qms-prev-commit-$(date +%Y%m%d-%H%M%S).txt`
4. Back up the database and attachments (dated files land in `$APP/backups/`):
   `cd "$APP" && sudo -u "$U" .venv/bin/python tools/backup_db.py --label pre-powerhut`
5. Back up the code (a dated tarball, excluding the venv):
   `sudo tar czf ~/qms-code-$(date +%Y%m%d-%H%M%S).tgz --exclude=.venv --exclude=backups -C "$APP" .`
6. Pull this branch and restart:
   `sudo -u "$U" git -C "$APP" fetch origin demo/powerhut-prep && sudo -u "$U" git -C "$APP" checkout -B demo/powerhut-prep origin/demo/powerhut-prep && sudo systemctl restart "$SVC" && sleep 3 && systemctl is-active "$SVC"`
7. *(Recommended, fixes blocker 1. It wipes hand-made changes on the box after
   taking its own dated backup. It refuses unless `.env` has
   `DB_NAME=qms_demo` and `QMS_DEMO_DATA=true`.)* Stop the app first, because
   a running app writes its in-memory copy back to the DB:
   `sudo systemctl stop "$SVC" && cd "$APP" && sudo -u "$U" .venv/bin/python tools/seed_demo.py --reset && sudo systemctl start "$SVC"`
8. Smoke check (expect `200`):
   `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:$(grep -E '^QMS_PORT=' "$APP/.env" | cut -d= -f2)/login`
   (if it runs under gunicorn on 8000 per DEPLOY.md: `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/login`)
9. **Rollback (one line):**
   `sudo -u "$U" git -C "$APP" checkout "$(cat $(ls -t ~/qms-prev-commit-*.txt | head -1))" && sudo systemctl restart "$SVC"`
   (if you also reseeded and want the old data back: restore the
   `backups/qms_demo-*-pre-demo-reset.sql` dump with `mysql`)

If step 1 shows the app runs as `python app.py` with no service, replace
`sudo systemctl restart "$SVC"` with stopping that process and starting
`.venv/bin/python app.py` again the way you started it before.
