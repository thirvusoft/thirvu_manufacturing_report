# Stock & Purchase Planning — Technical Notes

Route: `/app/stock-purchase-planning` · App: `manufacture` · Verified on ERPNext 16.63 / Frappe 16.65 (v15 field-compatible).

## Files
| File | Role |
|---|---|
| `manufacture/services/stock_purchase_planning.py` | Calculation engine (`Planner`, `plan_quantities`). Read-only. |
| `manufacture/manufacture/page/stock_purchase_planning/stock_purchase_planning.py` | Whitelisted API: report, drill-down, export, MR/PO creation, permissions, caching (5 min per user + filters; **Refresh** bypasses). |
| `.../stock_purchase_planning.js / .css / .json` | Desk page (render only), Page roles. |
| `manufacture/tests/test_stock_purchase_planning.py` | Formula + allocation tests (`bench --site <site> execute thirvu_manufacturing_report.tests.test_stock_purchase_planning.run`). |

## Source mapping
| Report field | Source |
|---|---|
| Total Stock | `Bin.actual_qty`, eligible warehouses only |
| Reservations | `Stock Reservation Entry`: `reserved_qty − delivered_qty − transferred_qty − consumed_qty`, docstatus 1, status not Draft/Delivered/Cancelled/Closed. `Bin.reserved_stock` and `Bin.reserved_qty` are **not** added (they mirror SRE / are SO demand), only compared to flag inconsistencies. PP→WO transfers are netted by `transferred_qty`, so they are not double counted. |
| SO requirement | `Sales Order Item`: `stock_qty − delivered_qty × conversion_factor` (stock items, not drop-ship; SO not Draft/On Hold/Completed/Closed) |
| WO requirement | `Work Order Item`: `required_qty − max(transferred_qty − returned_qty, consumed_qty)` (consumed only when *Skip Transfer*); customer-provided items excluded |
| PP requirement | `Production Plan Item` / `Production Plan Sub Assembly Item` (In House): only `planned_qty − ordered_qty` (portion not yet converted into WOs) exploded through `BOM Explosion Item` (if *include exploded items* and no sub-assembly rows) else `BOM Item` |
| Unplanned SO (manufactured FG) | FG shortfall = MAX(0, SO remaining − usable FG − open production); assigned to the latest SO lines first and exploded through `BOM Explosion Item` |
| Pending MR | `Material Request Item.stock_qty − ordered_qty` (both stock UOM), Purchase type, submitted, not Stopped/Ordered/Received |
| Pending PO | `(Purchase Order Item.qty − received_qty) × conversion_factor`; received_qty already includes stock-updating Purchase Invoices. Excludes subcontracted and drop-ship POs, On Hold/Closed/Completed |
| Expected receipt | `Purchase Order Item.expected_delivery_date`, else `schedule_date` |
| Open production (supply of manufactured items) | `Work Order.qty − produced_qty`, unconverted PP qty |

## Warehouse eligibility
All leaf, enabled warehouses of the company **except** Transit-type, rejected warehouses, default WIP/scrap warehouses (Manufacturing Settings), WIP/scrap warehouses of submitted Work Orders, and supplier warehouses on POs/Subcontracting Orders. If the user picks warehouses explicitly they are honoured (groups expand to children), and demand/MR/PO lines are filtered to those warehouses too.

## Scope & formulas
* **Overall**: every active SO/PP/WO line that passes the filters. **Order-wise**: lines whose document chain (SO → PP → WO) contains a selected document; downstream documents of a selection are included automatically.
* Reservation is *current* if its voucher is in scope, otherwise *other* (with reason shown).
* PO/MR applicability: unlinked (or linked to an inactive document) = common → applicable; linked to an in-scope document → applicable; linked to another active requirement → excluded. Links come from `sales_order`, `production_plan` on the line and from the source MR (`sales_order`, `production_plan`, `Material Request.work_order`).

```
Available   = Total − (Current Reserved + Other Reserved)
Usable      = Total − Other Reserved
Need to Buy = MAX(0, Required − Usable − Pending PO)        (0 for manufactured items → "To Manufacture")
New MR      = MAX(0, Need to Buy − Pending MR)
Excess      = MAX(0, Usable + Pending PO − Required)         (order-wise label: Projected Surplus)
Excess MR   = MAX(0, Pending MR − Need to Buy)
```
Manufactured = item has a BOM and is not (`is_purchase_item` and default MR type *Purchase*).

## Allocation (drill-down → Requirements)
Lines sorted by required date, then WO → PP → SO, then document/row. Each line takes: own reservation → free stock → PO linked to it → common PO (by expected date). Each pool is consumed once. PO quantity arriving after the line's required date is "PO Late" → **Delivery Delay** status.

## Actions
* **Create MR**: server recomputes; requests only `New MR Required`; target warehouse = Item Default → most-used demand warehouse → Stock Settings default. In order-wise mode with one selected document the MR line is linked to it. Draft only.
* **Create PO**: server recomputes `Need to Buy`; consumes applicable pending MR lines first (linked `material_request_item`, MR UOM), remainder in purchase UOM. Draft only.
* Both warn if drafts for the same items already exist (duplicate guard).

## Known limitations
* MOQ, safety stock and order multiples are out of scope (by specification).
* PP-level SREs are treated as belonging to the whole PP, not to individual SOs inside it.
* Purchase Receipt returns are not added back to pending PO.

## Test results (2026-12-22, manufacturing.local)
* Unit: 6/6 pass, including all five sample rows from the specification (Cement, Sand, Chemical, Pigment, Aggregate) and scenarios: no reservation, fully reserved current/other, MR without PO, excess MR, partial PO, manufactured FG, negative stock, competing orders for common stock, competing orders for a common PO, PO after required date, linked PO isolation.
* Live data: 264 items, overall and order-wise (WO) modes, drill-down, CSV/XLSX export, draft MR (3 lines) and draft PO (MR-linked + unlinked lines) created and rolled back.
