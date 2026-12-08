# Area: Bills of quantities (BOQ)

A **BOQ** is the priced schedule of a job: line items with quantity, unit and
rates. Each line can carry a **supply** rate (material) and an **installation**
rate (work). Contract value = supply value + installation value, excluding GST.

## Revisions
A BOQ is never edited after it is used. A change makes a NEW revision (rev 0,
rev 1, ...) that supersedes the old one. Only the CURRENT (latest) revision
counts. Never add revisions together. RA bills raised against an older
revision still count as billed against the same BOQ chain.

## Tools
- `list_boqs(project)`: current revision of every BOQ, with supply,
  installation and contract value, and how many lines it has.
- `boq_billing_status(boq)`: for one BOQ, how much has been billed on issued
  RA bills (by supply and installation), the % billed and what is unbilled.
  Give the BOQ number (e.g. HG/BOQ/26-27/0002) or part of the project name.

## Words people use
BOQ, schedule, contract value, revision, "kitna bill hona baaki hai"
(how much is left to bill).

## Watch out
- "Billed" here is excluding GST, because the BOQ is excluding GST.
- If several BOQs match, the tool returns the list. Ask which one.
