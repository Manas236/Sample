"""
material_seed.py: DEMO BRANCH. The Stores module's demo data for Helios Grid.
==============================================================================
Built 5 December 2026. Run ONLY through `tools/seed_demo.py`, which calls
`build()` after the solar demo (`solar_seed.py`) on a fresh seed, or on its own
as a TOP-UP on a demo database that already holds Helios but no materials.

What it writes, all through the application's own routes (a test client
signed in as the user who would do each job):

* about thirty solar materials (modules in two technologies and several
  wattages, string and hybrid inverters, mounting members, DC and AC cable by
  the metre, MC4 connectors, earthing, lightning arresters, ACDB/DCDB,
  conduit, tray, fasteners) with reorder levels;
* two NEW projects, a 1 MWp ground-mount and an 8 kWp residential bungalow,
  each with its client and site address and a small BOQ, beside Helios's two
  rooftops (an industrial shed roof and a housing society);
* BOQ line to material mappings on all four projects. Picked by hand, line by
  line, here in `MAPPINGS`; a line whose unit differs from every material's
  (Project 1's structure, priced per kWp) stays unmapped on purpose;
* about sixty days of movements ending TODAY: receipts from Helios's vendors
  at moving rates (so the weighted average moves), issues to the four sites,
  daily consumption logged by the operations head, two returns and one
  wrong issue corrected by a reversing entry;
* four materials end at or below their reorder level (`LOW_AT_END`).

Dates are relative to the day it runs: the last day of history is today, so
"used today" on the dashboard is filled on the day of the seed (not on a
Sunday, when the sites are shut). Every movement's `created_at` is the real
time it was posted, as for any entry; its `date` is the business date.

IDEMPOTENT: `state()` says "absent", "complete" or "partial". `build()` runs
only on "absent"; the tool reports "complete" as already done and refuses
"partial" (a seed interrupted half way), because finishing it would mean
guessing which half exists. `--reset` is the way out of that.

Every name, number and address here is invented. No em dashes in new names.
"""

import datetime as _dt
import json

import demo_seed as DS
import solar_seed as SS

_L = DS._line

# =============================================================================
# THE MATERIAL MASTER
# =============================================================================
# (code, name, category, unit, hsn, reorder level)
ITEMS = [
    ("MOD-PERC-540", "Mono PERC half-cut module 540 Wp", "Modules", "Nos", "8541", 40),
    ("MOD-PERC-550", "Mono PERC half-cut module 550 Wp, DCR", "Modules", "Nos", "8541", 30),
    ("MOD-TOP-575", "TOPCon bifacial module 575 Wp, dual glass", "Modules", "Nos", "8541", 100),
    ("MOD-TOP-580", "TOPCon bifacial module 580 Wp, dual glass", "Modules", "Nos", "8541", 120),
    ("INV-STR-10", "Three-phase string inverter 10 kW", "Inverters", "Nos", "8504", 1),
    ("INV-STR-50", "Three-phase string inverter 50 kW", "Inverters", "Nos", "8504", 1),
    ("INV-STR-100", "Three-phase string inverter 100 kW", "Inverters", "Nos", "8504", 2),
    ("INV-HYB-5", "Hybrid inverter 5 kW, single phase, battery ready", "Inverters", "Nos", "8504", 2),
    ("INV-HYB-8", "Hybrid inverter 8 kW, three phase, battery ready", "Inverters", "Nos", "8504", 1),
    ("MMS-RAIL-42", "Aluminium mounting rail 4.2 m", "Mounting structure", "Length", "7610", 150),
    ("MMS-CLAMP-MID", "Mid clamp with T-bolt, aluminium", "Mounting structure", "Nos", "7616", 300),
    ("MMS-CLAMP-END", "End clamp with T-bolt, aluminium", "Mounting structure", "Nos", "7616", 150),
    ("MMS-GM-COL", "Ground-mount column, C-section HDG, 2.4 m", "Mounting structure", "Nos", "7308", 80),
    ("MMS-GM-PURLIN", "Ground-mount purlin, C-section HDG, 5.5 m", "Mounting structure", "Nos", "7308", 120),
    ("DC-4SQ", "Solar DC cable 4 sq mm, EN 50618", "DC cable", "Mtr", "8544", 1000),
    ("DC-6SQ", "Solar DC cable 6 sq mm, EN 50618", "DC cable", "Mtr", "8544", 500),
    ("AC-95-AL", "AC cable 3.5C x 95 sq mm Al armoured", "AC cable", "Mtr", "8544", 100),
    ("AC-6-CU", "AC cable 4C x 6 sq mm Cu armoured", "AC cable", "Mtr", "8544", 50),
    ("MC4-PAIR", "MC4 connector pair, 1500 V", "Connectors", "Nos", "8536", 150),
    ("EARTH-KIT", "Chemical earthing kit, 3 m electrode with pit", "Earthing and protection", "Set", "8538", 6),
    ("LA-ESE", "ESE lightning arrester with mast and earthing", "Earthing and protection", "Set", "8535", 1),
    ("DCDB-2IN", "DCDB 2-in 1-out with DC fuses and SPD", "Distribution boxes", "Set", "8537", 2),
    ("ACDB-10", "ACDB for 10 kW with MCB, SPD and meter", "Distribution boxes", "Set", "8537", 1),
    ("ACDB-60", "ACDB for 60 kW with MCCB, SPD and meter", "Distribution boxes", "Set", "8537", 0),
    ("ACDB-350", "ACDB for 350 kW with MCCB incomer, SPD and meter", "Distribution boxes", "Set", "8537", 0),
    ("CND-PVC-25", "PVC conduit 25 mm, heavy duty", "Conduits and trays", "Mtr", "3917", 200),
    ("TRAY-GI-100", "GI perforated cable tray 100 mm", "Conduits and trays", "Mtr", "7308", 50),
    ("FST-SS-M8", "SS 304 bolt set M8 x 25 with nut and washers", "Fasteners and consumables", "Nos", "7318", 500),
    ("TIE-UV-300", "UV-resistant cable tie 300 mm, pack of 100", "Fasteners and consumables", "Box", "3926", 10),
]
CODES = [c for c, *_ in ITEMS]

# The four that end at or below their reorder level. A test holds this.
LOW_AT_END = {"MOD-PERC-550", "MOD-TOP-580", "MC4-PAIR", "EARTH-KIT"}

# =============================================================================
# THE TWO NEW PROJECTS
# =============================================================================
ADDRESSES = [
    SS._addr("krishna", "Krishna Valley Agro Industries, Head Office", "billing",
             "Krishna Valley Agro Industries Pvt Ltd", "Mr. K. Director",
             "Survey No. 41, Example Agro Estate", "Bhigwan Road", "Baramati", "413102",
             "+91 98200 10011", "projects@krishnavalleyagro.example", "27AAACK0000V1ZH"),
    SS._addr("krishna_site", "Krishna Valley Agro Industries, Solar Plant Land", "site",
             "Krishna Valley Agro Industries Pvt Ltd", "Site In-charge",
             "Gat No. 210-213, Example Village", "Bhigwan Road", "Baramati", "413102",
             "+91 98200 10012", "site@krishnavalleyagro.example", ""),
    SS._addr("deshmukh", "Deshmukh Residence", "billing", "Mr. and Mrs. Deshmukh",
             "Mr. A. Deshmukh", "Bungalow 7, Example Lane", "Baner", "Pune", "411045",
             "+91 98200 10013", "deshmukh.home@example.com", ""),
    SS._addr("deshmukh_site", "Deshmukh Residence, Roof", "site", "Mr. and Mrs. Deshmukh",
             "Mr. A. Deshmukh", "Bungalow 7, Example Lane", "Baner", "Pune", "411045",
             "+91 98200 10013", "deshmukh.home@example.com", ""),
]

PROJECT_3 = {"name": "Krishna Valley Agro, 1 MWp Ground-mount",
             "client": "Krishna Valley Agro Industries Pvt Ltd",
             "notes": "DEMO DATA. 1 MWp DC ground-mount on 4.5 acres for captive use, Baramati."}
PROJECT_4 = {"name": "Deshmukh Bungalow, 8 kWp Rooftop", "client": "Mr. and Mrs. Deshmukh",
             "notes": "DEMO DATA. 8.12 kWp residential rooftop with a hybrid inverter, Baner."}


def _meta(project, acct, site, date, notes, payment, delivery):
    b = next(a for a in ADDRESSES if a["key"] == acct)
    s = next(a for a in ADDRESSES if a["key"] == site)
    return {"project_name": project["name"], "site_location": f"{s['line1']}, {s['city']}",
            "date": date, "rate_basis_label": "Helios cost sheet, Nov 2026",
            "account_name": b["company"], "contact_person": b["contact_name"],
            "bill_addr": f"{b['line1']}, {b['line2']}", "bill_state": b["state"],
            "bill_city": b["city"], "bill_pin": b["pincode"], "bill_gstin": b["gstin"],
            "ship_acct_name": s["label"], "ship_addr": f"{s['line1']}, {s['line2']}",
            "ship_state": s["state"], "ship_city": s["city"], "ship_pin": s["pincode"],
            "payment_terms": payment, "delivery_terms": delivery, "notes": notes}


BOQ3_LINES = [
    _L("A", "1", "TOPCon bifacial module 580 Wp, dual glass", "Nos", qty=1724,
       s_base=14100, s_pct=7, i_base=300, i_pct=15, hsn="8541", s_gst=5),
    _L("A", "2", "Three-phase string inverter, 100 kW", "Nos", qty=8,
       s_base=262000, s_pct=8, i_base=8000, i_pct=10, hsn="8504", s_gst=5),
    _L("B", "1", "Ground-mount column, C-section HDG, 2.4 m", "Nos", qty=1100,
       s_base=2400, s_pct=12, i_base=450, i_pct=15, hsn="7308"),
    _L("B", "2", "Ground-mount purlin, C-section HDG, 5.5 m", "Nos", qty=1500,
       s_base=3150, s_pct=12, i_base=300, i_pct=15, hsn="7308"),
    _L("C", "1", "Solar DC cable 4 sq mm, EN 50618", "Mtr", qty=9000,
       s_base=57, s_pct=10, i_base=10, i_pct=15, hsn="8544"),
    _L("C", "2", "Solar DC cable 6 sq mm, EN 50618", "Mtr", qty=1500,
       s_base=84, s_pct=10, i_base=12, i_pct=15, hsn="8544"),
    _L("C", "3", "MC4 connector pair, 1500 V", "Nos", qty=520,
       s_base=98, s_pct=15, i_base=20, i_pct=15, hsn="8536"),
    _L("C", "4", "Chemical earthing kit, 3 m electrode with pit", "Set", qty=12,
       s_base=6100, s_pct=12, i_base=1300, i_pct=15, hsn="8538"),
    _L("C", "5", "ESE lightning arrester with mast and earthing", "Set", qty=2,
       s_base=38500, s_pct=12, i_base=4000, i_pct=15, hsn="8535"),
    _L("C", "6", "PVC conduit 25 mm, heavy duty", "Mtr", qty=600,
       s_base=32, s_pct=15, i_base=15, i_pct=15, hsn="3917"),
    _L("C", "7", "GI perforated cable tray 100 mm", "Mtr", qty=400,
       s_base=310, s_pct=12, i_base=60, i_pct=15, hsn="7308"),
    _L("C", "8", "SS 304 bolt set M8 x 25 with nut and washers", "Nos", qty=6000,
       s_base=15, s_pct=15, hsn="7318"),
    _L("D", "1", "Pile foundations, augered, M25 concrete", "Nos", qty=1100,
       i_base=1650, i_pct=15, hsn="", sac="9954"),
    _L("D", "2", "Testing and commissioning, SLD and as-built drawings", "Lot", qty=1,
       i_base=120000, i_pct=20, hsn="", sac="9954"),
]

BOQ4_LINES = [
    _L("A", "1", "TOPCon bifacial module 580 Wp, dual glass", "Nos", qty=14,
       s_base=14300, s_pct=10, i_base=400, i_pct=15, hsn="8541", s_gst=5),
    _L("A", "2", "Hybrid inverter 8 kW, three phase, battery ready", "Nos", qty=1,
       s_base=92000, s_pct=12, i_base=3500, i_pct=10, hsn="8504", s_gst=5),
    _L("B", "1", "Aluminium mounting rail 4.2 m", "Length", qty=16,
       s_base=1480, s_pct=15, i_base=150, i_pct=15, hsn="7610"),
    _L("B", "2", "Mid clamp with T-bolt, aluminium", "Nos", qty=24,
       s_base=40, s_pct=15, hsn="7616"),
    _L("B", "3", "End clamp with T-bolt, aluminium", "Nos", qty=8,
       s_base=42, s_pct=15, hsn="7616"),
    _L("C", "1", "Solar DC cable 4 sq mm, EN 50618", "Mtr", qty=120,
       s_base=57, s_pct=15, i_base=12, i_pct=15, hsn="8544"),
    _L("C", "2", "AC cable 4C x 6 sq mm Cu armoured", "Mtr", qty=25,
       s_base=245, s_pct=15, i_base=25, i_pct=15, hsn="8544"),
    _L("C", "3", "MC4 connector pair, 1500 V", "Nos", qty=8,
       s_base=98, s_pct=20, hsn="8536"),
    _L("C", "4", "Chemical earthing kit, 3 m electrode with pit", "Set", qty=2,
       s_base=6100, s_pct=15, i_base=1300, i_pct=15, hsn="8538"),
    _L("C", "5", "ACDB for 10 kW with MCB, SPD and meter", "Set", qty=1,
       s_base=14500, s_pct=15, i_base=1500, i_pct=10, hsn="8537"),
    _L("C", "6", "PVC conduit 25 mm, heavy duty", "Mtr", qty=60,
       s_base=32, s_pct=20, i_base=15, i_pct=15, hsn="3917"),
    _L("D", "1", "Installation, testing and net-meter application", "Lot", qty=1,
       i_base=18000, i_pct=20, hsn="", sac="9954"),
]

# =============================================================================
# BOQ LINE -> MATERIAL, BY HAND. Keyed (section, item_no); P1..P4 as above.
# Project 1's B-section structure is priced per kWp and its walkway, logger
# and net meter are not stocked, so they stay unmapped: the project page lists
# them as supply lines not mapped, which is the point.
# =============================================================================
MAPPINGS = {
    "P1": {("A", "1"): "MOD-TOP-575", ("A", "2"): "INV-STR-100", ("A", "3"): "INV-STR-50",
           ("C", "1.1"): "DC-4SQ", ("C", "1.2"): "DC-6SQ", ("C", "2"): "AC-95-AL",
           ("C", "3"): "DCDB-2IN", ("C", "4"): "ACDB-350", ("C", "5"): "EARTH-KIT",
           ("C", "6"): "LA-ESE", ("C", "7"): "MC4-PAIR"},
    "P2": {("A", "1"): "MOD-PERC-550", ("A", "2"): "INV-STR-50", ("A", "3"): "INV-STR-10",
           ("C", "1"): "DC-4SQ", ("C", "2"): "ACDB-60", ("C", "3"): "EARTH-KIT"},
    "P3": {("A", "1"): "MOD-TOP-580", ("A", "2"): "INV-STR-100", ("B", "1"): "MMS-GM-COL",
           ("B", "2"): "MMS-GM-PURLIN", ("C", "1"): "DC-4SQ", ("C", "2"): "DC-6SQ",
           ("C", "3"): "MC4-PAIR", ("C", "4"): "EARTH-KIT", ("C", "5"): "LA-ESE",
           ("C", "6"): "CND-PVC-25", ("C", "7"): "TRAY-GI-100", ("C", "8"): "FST-SS-M8"},
    "P4": {("A", "1"): "MOD-TOP-580", ("A", "2"): "INV-HYB-8", ("B", "1"): "MMS-RAIL-42",
           ("B", "2"): "MMS-CLAMP-MID", ("B", "3"): "MMS-CLAMP-END", ("C", "1"): "DC-4SQ",
           ("C", "2"): "AC-6-CU", ("C", "3"): "MC4-PAIR", ("C", "4"): "EARTH-KIT",
           ("C", "5"): "ACDB-10", ("C", "6"): "CND-PVC-25"},
}

# =============================================================================
# SIXTY DAYS OF HISTORY. Offsets are days before today (0 = today).
# =============================================================================
SUPPLIERS = {"sun": ("SunPeak Solar Distributors", "SPD/INV"),
             "bright": ("BrightVolt Solar Traders Pvt Ltd", "BVT/INV"),
             "power": ("PowerWave Inverters Pvt Ltd", "PWI/INV"),
             "steel": ("Steelform Fabricators", "SF/INV"),
             "konnect": ("Konnect Cables & BOS Pvt Ltd", "KCB/INV")}

# code: [(offset, qty, rate, supplier key)]
RECEIPTS = {
    "MOD-PERC-540": [(57, 80, 11900, "bright")],
    "MOD-PERC-550": [(56, 120, 12800, "sun")],
    "MOD-TOP-575": [(59, 300, 13900, "sun"), (40, 200, 13700, "sun"), (18, 150, 14200, "bright")],
    "MOD-TOP-580": [(30, 400, 14100, "sun"), (12, 400, 14000, "sun")],
    "INV-STR-10": [(55, 3, 47000, "power")],
    "INV-STR-50": [(55, 4, 138000, "power")],
    "INV-STR-100": [(50, 3, 265000, "power"), (20, 7, 258000, "power")],
    "INV-HYB-5": [(45, 5, 68000, "power")],
    "INV-HYB-8": [(40, 3, 92000, "power")],
    "MMS-RAIL-42": [(59, 900, 1450, "steel"), (30, 600, 1480, "steel")],
    "MMS-CLAMP-MID": [(59, 2000, 38, "steel"), (25, 1500, 40, "steel")],
    "MMS-CLAMP-END": [(59, 600, 42, "steel")],
    "MMS-GM-COL": [(28, 500, 2350, "steel"), (20, 400, 2400, "steel")],
    "MMS-GM-PURLIN": [(28, 800, 3100, "steel"), (14, 600, 3150, "steel")],
    "DC-4SQ": [(58, 5000, 56, "konnect"), (35, 4000, 58, "konnect"), (15, 5000, 57, "konnect")],
    "DC-6SQ": [(58, 2500, 84, "konnect")],
    "AC-95-AL": [(45, 300, 610, "konnect")],
    "AC-6-CU": [(40, 200, 245, "konnect")],
    "MC4-PAIR": [(58, 300, 95, "konnect"), (30, 200, 98, "konnect")],
    "EARTH-KIT": [(55, 20, 6100, "konnect")],
    "LA-ESE": [(50, 5, 38500, "konnect")],
    "DCDB-2IN": [(50, 8, 9800, "konnect")],
    "ACDB-10": [(20, 3, 14500, "konnect")],
    "ACDB-60": [(35, 1, 62000, "konnect")],
    "ACDB-350": [(36, 1, 285000, "konnect")],
    "CND-PVC-25": [(58, 1500, 32, "konnect")],
    "TRAY-GI-100": [(45, 300, 310, "konnect")],
    "FST-SS-M8": [(59, 6000, 14, "steel"), (30, 4000, 15, "steel")],
    "TIE-UV-300": [(58, 60, 180, "konnect")],
}

# code: {project key: [(offset, qty)]}
ISSUES = {
    "MOD-PERC-550": {"P2": [(44, 60), (38, 50)]},
    "MOD-TOP-575": {"P1": [(57, 120), (50, 120), (36, 120), (28, 120), (15, 60)]},
    "MOD-TOP-580": {"P3": [(26, 200), (20, 200), (10, 200), (5, 150)], "P4": [(11, 14)]},
    "INV-STR-10": {"P2": [(30, 1)]},
    "INV-STR-50": {"P1": [(33, 1)], "P2": [(30, 1)]},
    "INV-STR-100": {"P1": [(33, 3)], "P3": [(14, 4)]},
    "INV-HYB-8": {"P4": [(10, 1)]},
    "MMS-RAIL-42": {"P1": [(56, 250), (45, 250), (30, 250), (16, 150)], "P4": [(11, 16)]},
    "MMS-CLAMP-MID": {"P1": [(56, 500), (45, 500), (30, 400)], "P4": [(11, 30)]},
    "MMS-CLAMP-END": {"P1": [(56, 150), (45, 150), (30, 100)], "P4": [(11, 8)]},
    "MMS-GM-COL": {"P3": [(25, 300), (18, 300), (9, 200)]},
    "MMS-GM-PURLIN": {"P3": [(24, 400), (17, 400), (8, 350)]},
    "DC-4SQ": {"P1": [(52, 1500), (40, 1500), (25, 1000)], "P2": [(40, 500), (28, 400)],
               "P3": [(20, 2000), (8, 2000)], "P4": [(10, 120)]},
    "DC-6SQ": {"P1": [(48, 800), (30, 700)], "P3": [(19, 300)]},
    "AC-95-AL": {"P1": [(33, 180)]},
    "AC-6-CU": {"P2": [(30, 60)], "P4": [(10, 25)]},
    "MC4-PAIR": {"P1": [(52, 80), (40, 80)], "P2": [(40, 30)], "P3": [(20, 150), (8, 120)],
                 "P4": [(10, 10)]},
    "EARTH-KIT": {"P1": [(40, 8)], "P2": [(28, 4)], "P3": [(15, 4)], "P4": [(9, 2)]},
    "LA-ESE": {"P1": [(33, 2)], "P3": [(12, 1)]},
    "DCDB-2IN": {"P1": [(33, 4)]},
    "ACDB-10": {"P4": [(10, 1)]},
    "ACDB-60": {"P2": [(30, 1)]},
    "ACDB-350": {"P1": [(32, 1)]},
    "CND-PVC-25": {"P1": [(50, 400), (35, 300)], "P2": [(40, 150)], "P3": [(18, 300)],
                   "P4": [(10, 60)]},
    "TRAY-GI-100": {"P1": [(42, 120)], "P3": [(16, 80)]},
    "FST-SS-M8": {"P1": [(56, 1500), (45, 1500), (30, 1200)], "P3": [(24, 1500), (12, 1500)],
                  "P4": [(11, 100)]},
    "TIE-UV-300": {"P1": [(52, 15), (35, 15)], "P2": [(40, 5)], "P3": [(20, 10)], "P4": [(10, 1)]},
}

# (offset, code, project key, qty, remarks): surplus sent back to the store.
RETURNS = [(6, "DC-4SQ", "P1", 200, "Surplus after string runs, shed 3"),
           (12, "CND-PVC-25", "P2", 10, "Surplus conduit after terrace work")]

# One wrong issue (an extra nought) corrected by a reversing entry the same
# day, then the right quantity issued. (offset, code, project, wrong qty, reason)
WRONG_ISSUE = (28, "DC-4SQ", "P2", 4000,
               "Wrong quantity keyed: 4000 instead of 400. The correct issue follows.")

AREAS = {"P1": ["Shed 1", "Shed 2", "Shed 3"], "P2": ["Wing A terrace", "Wing B terrace"],
         "P3": ["Block 1", "Block 2", "Block 3", "Block 4", "Block 5", "Block 6"],
         "P4": ["Main roof"]}
ACTIVITY = {"Modules": "modules fixed", "Inverters": "inverter mounted and terminated",
            "Mounting structure": "structure erected", "DC cable": "DC strings run",
            "AC cable": "AC run to ACDB", "Connectors": "string connectors crimped",
            "Earthing and protection": "earthing done", "Distribution boxes": "box installed",
            "Conduits and trays": "conduit and tray laid",
            "Fasteners and consumables": "fixing work"}


def _consumption_plan(code, cat, proj, offset, qty):
    """[(offset, qty, remarks)] for one issue: used up over the working days
    after it (Sundays off, except today), 90% if it is more than two weeks
    old, 55% if newer. Small lots (five or fewer) go in one day."""
    if offset < 1:
        return []
    today = _dt.date.today()
    if qty <= 5:
        day = max(offset - 3, 0)
        return [(day, qty, f"{AREAS[proj][0]}: {ACTIVITY.get(cat, 'used')}")]
    total = int(qty * (0.9 if offset > 14 else 0.55))
    days = [o for o in range(offset - 1, max(offset - 12, -1), -1)
            if o == 0 or (today - _dt.timedelta(days=o)).weekday() != 6]
    if not days or total <= 0:
        return []
    each, extra = divmod(total, len(days))
    out = []
    for i, o in enumerate(days):
        q = each + (1 if i < extra else 0)
        if q > 0:
            area = AREAS[proj][i % len(AREAS[proj])]
            out.append((o, q, f"{area}: {ACTIVITY.get(cat, 'used')}"))
    return out


def plan() -> list:
    """Every movement, in the order it will be posted: by date, then
    receipts, issues, returns, consumption. Each is a dict with `kind`,
    `offset`, `code`, `user` and the form fields. A pure function of the
    tables above and today's date, so a test can check the arithmetic."""
    cat = {c: k for c, _n, k, *_ in ITEMS}
    out = []
    for code, rows in RECEIPTS.items():
        for n, (o, q, rate, sup) in enumerate(rows):
            name, prefix = SUPPLIERS[sup]
            out.append({"kind": "inward", "offset": o, "code": code, "user": "purchase",
                        "qty": q, "rate": rate, "supplier": name,
                        "ref_doc": f"{prefix}/{2600 + o * 7 + n}", "remarks": ""})
    for code, by_proj in ISSUES.items():
        for proj, rows in by_proj.items():
            for o, q in rows:
                out.append({"kind": "issue", "offset": o, "code": code, "user": "purchase",
                            "proj": proj, "qty": q, "remarks": ""})
                for co, cq, rem in _consumption_plan(code, cat[code], proj, o, q):
                    out.append({"kind": "consume", "offset": co, "code": code,
                                "user": "operations", "proj": proj, "qty": cq, "remarks": rem})
    for o, code, proj, q, rem in RETURNS:
        out.append({"kind": "return", "offset": o, "code": code, "user": "operations",
                    "proj": proj, "qty": q, "remarks": rem})
    rank = {"inward": 0, "issue": 1, "return": 2, "consume": 3}
    out.sort(key=lambda m: (-m["offset"], rank[m["kind"]], m["code"], m.get("proj", "")))
    return out


# =============================================================================
# STATE, AND THE BUILD
# =============================================================================
def state(store) -> str:
    """"absent", "complete" or "partial" (see the module docstring)."""
    have = {i.get("code") for i in (store.get("stock_items") or {}).values()}
    names = {p.get("name") for p in (store.get("projects") or {}).values()}
    ours = set(CODES) & have
    projects = {PROJECT_3["name"], PROJECT_4["name"]} & names
    if not ours and not projects:
        return "absent"
    if ours == set(CODES) and len(projects) == 2 and (store.get("stock_moves") or {}) \
            and any((store.get("boq_item_maps") or {}).values()):
        return "complete"
    return "partial"


STOCK_PERMS = {"owner": ("stock.manage", "stock.view"),
               "purchase": ("stock.inward", "stock.issue"),
               "operations": ("stock.consume", "stock.issue", "stock.reverse")}


def permission_problems(auth) -> list:
    """What stops the seed users from doing their part, in plain words."""
    out = []
    for username, perms in STOCK_PERMS.items():
        u = auth.find_user(username)
        if u is None:
            out.append(f"no user {username!r}")
            continue
        missing = [p for p in perms if p not in auth.permissions_of(u)]
        if missing:
            out.append(f"{username} lacks {', '.join(missing)}")
    return out


def _as(d, auth, username):
    u = auth.find_user(username)
    with d.c.session_transaction() as sess:
        sess[auth.SESSION_KEY] = u["id"]


def _project_id(store, name):
    return next((pid for pid, p in (store.get("projects") or {}).items()
                 if p.get("name") == name), "")


def _move(d, url, fields, label):
    before = len(d.store.get("stock_moves") or {})
    r = d.c.post(url, data=fields)
    if len(d.store.get("stock_moves") or {}) != before + 1:
        raise DS.SeedError(f"POST {url} ({label}) saved nothing: "
                           f"{DS._error_of(r.get_data(as_text=True))}")
    return max(d.store["stock_moves"].values(), key=lambda m: m.get("seq", 0))


def build(client, store, auth) -> dict:
    """Write everything above through `client`. The caller has checked
    `state(store) == "absent"` and `permission_problems(auth) == []`."""
    import stock
    d = DS._Driver(client, store)
    today = _dt.date.today()
    day = lambda o: (today - _dt.timedelta(days=o)).isoformat()   # noqa: E731
    ids = {"items": {}, "projects": {}, "boqs": {}}

    # Masters, as the owner: addresses, projects, their BOQs, the material master.
    _as(d, auth, "owner")
    addr = {a["key"]: d.submit("/address/add", "label", {k: v for k, v in a.items() if k != "key"},
                               "addresses") for a in ADDRESSES}
    ids["projects"]["P1"] = _project_id(store, SS.PROJECT_1["name"])
    ids["projects"]["P2"] = _project_id(store, SS.PROJECT_2["name"])
    ids["projects"]["P3"] = d.submit("/projects/create", "name", {
        **PROJECT_3, "site_address_id": addr["krishna_site"]}, "projects")
    ids["projects"]["P4"] = d.submit("/projects/create", "name", {
        **PROJECT_4, "site_address_id": addr["deshmukh_site"]}, "projects")
    if not (ids["projects"]["P1"] and ids["projects"]["P2"]):
        raise DS.SeedError("the solar demo's two projects are not in the database")
    start = day(60)
    for key, project, lines, acct, site, notes, pay, deliv in (
            ("P3", PROJECT_3, BOQ3_LINES, "krishna", "krishna_site",
             "DEMO DATA. 1 MWp DC ground-mount, 1724 modules on fixed-tilt structure.",
             "20% advance, 70% against delivery pro rata, 10% on commissioning", "FOR site, Baramati"),
            ("P4", PROJECT_4, BOQ4_LINES, "deshmukh", "deshmukh_site",
             "DEMO DATA. 8.12 kWp residential rooftop, hybrid inverter, battery later.",
             "50% advance, 50% on commissioning", "FOR site, Baner")):
        pid = ids["projects"][key]
        d.submit(f"/boq/create?project_id={pid}", "boq_json", {
            **_meta(project, acct, site, start, notes, pay, deliv),
            "boq_json": json.dumps({"sections": SS.BOQ_SECTIONS, "lines": lines}),
            "rev_no": "0", "supersedes": "", "project_id": pid}, "boqs")
    for code, name, cat, unit, hsn, level in ITEMS:
        ids["items"][code] = d.submit("/stock/items/new", "code", {
            "code": code, "name": name, "category": cat, "unit": unit, "hsn": hsn,
            "reorder_level": str(level), "notes": "DEMO DATA."}, "stock_items")

    # The mappings, line by line, on each project's current BOQ.
    for key, by_line in MAPPINGS.items():
        pid = ids["projects"][key]
        boqs = stock.current_boqs(pid)
        if len(boqs) != 1:
            raise DS.SeedError(f"{key}: expected one current BOQ, found {len(boqs)}")
        b = boqs[0]
        ids["boqs"][key] = b["id"]
        lines = {(li["section"], li["item_no"]): li for li in b.get("line_items") or []
                 if not li.get("is_header")}
        form = {}
        for k, code in by_line.items():
            if k not in lines:
                raise DS.SeedError(f"{key}: BOQ has no line {k[0]}-{k[1]}")
            form[f"map_{lines[k]['line_id']}"] = ids["items"][code]
        r = d.c.post(f"/stock/boq/{b['id']}/map", data=form)
        if r.status_code != 302:
            raise DS.SeedError(f"{key}: mapping refused: {DS._error_of(r.get_data(as_text=True))}")

    # The history, by date, each movement as the user who would post it.
    url = {"inward": "/stock/inward", "issue": "/stock/issue", "return": "/stock/return",
           "consume": "/stock/consume"}
    wrong = WRONG_ISSUE
    who = None
    for m in plan():
        if (m["kind"], m["offset"], m["code"], m.get("proj")) == ("issue",) + wrong[:3]:
            # The keying mistake, put right by a reversal, before the true issue.
            if who != "purchase":
                _as(d, auth, "purchase"); who = "purchase"
            bad = _move(d, url["issue"], {"date": day(wrong[0]), "item_id": ids["items"][wrong[1]],
                                          "project_id": ids["projects"][wrong[2]],
                                          "qty": str(wrong[3]), "remarks": ""}, "wrong issue")
            _as(d, auth, "operations"); who = "operations"
            before = len(store["stock_moves"])
            d.c.post(f"/stock/reverse/{bad['id']}", data={"date": day(wrong[0]), "reason": wrong[4]})
            if len(store["stock_moves"]) != before + 1:
                raise DS.SeedError("the demo reversal was not saved")
        if who != m["user"]:
            _as(d, auth, m["user"]); who = m["user"]
        fields = {"date": day(m["offset"]), "item_id": ids["items"][m["code"]],
                  "qty": str(m["qty"]), "remarks": m.get("remarks", "")}
        if m["kind"] == "inward":
            fields.update(rate=str(m["rate"]), supplier=m["supplier"], ref_doc=m["ref_doc"])
        else:
            fields["project_id"] = ids["projects"][m["proj"]]
        _move(d, url[m["kind"]], fields, f"{m['kind']} {m['code']}")
    _as(d, auth, "owner")
    ids["moves"] = len(store.get("stock_moves") or {})
    return ids
