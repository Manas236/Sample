# Area: Stores (stock, material balance, consumption)

The store tracks material: **received** into the main store (inward),
**issued** from the store to a project site, **returned** from a site to the
store, and **consumed** (used up) at a site. Mistakes are corrected by a
reversal entry; reversed entries are already netted out in every figure.

- **Balance** is what is on hand, in the main store and at each site.
- **Value** is at weighted-average cost.
- **Reorder level**: when main-store stock is at or below it, the material is
  "low" and should be restocked.
- **Planned vs actual** for a project compares the BOQ quantity (for materials
  mapped to BOQ lines) with what was issued and consumed. "Issued above plan"
  or "used above plan" is worth flagging.

## Tools
- `low_stock`: materials at or below reorder level, lowest cover first.
- `stock_balance(material)`: quantity and value on hand, by location.
- `material_consumption(project, date_from, date_to)`: what was used at
  sites and its value.
- `project_material_status(project)`: one project's planned vs issued vs
  consumed per material.

## Words people use
stock, maal, saman, samaan, khatam (finished/run out), godown, reorder,
restock, inventory, consumption, issued.

## Watch out
- Quantities have units (Nos, Mtr, Set, kg...). Always say the unit.
