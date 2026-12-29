# Sales Order Manufacturing Tracker — Field & Document Mapping

Verified against the installed versions: **Frappe 16.65.0, ERPNext 16.63.0, HRMS 16.60.3, India Compliance 16.12.0, flowcon 0.0.1** (site `manufacturing.local`).
Primary tracking key: **Sales Order Item row ID** (`tabSales Order Item.name`). Item code alone is never used to link documents, except for flowcon Marketing WorkOrders (see §2), which have no row link.

Only submitted documents (`docstatus = 1`) give quantities. Cancelled documents (`docstatus = 2`) are always excluded. Draft documents are shown only where marked "draft".

## 1. Standard ERPNext chain

| From | To | Link used | Notes |
|---|---|---|---|
| Sales Order | Sales Order Item | `parent` | Open SOs only: `docstatus=1`, status not Closed/Cancelled |
| Sales Order Item | Production Plan Item | `sales_order_item` (with `sales_order` set) | Plan per order line |
| Sales Order Item | Production Plan Item Reference | `sales_order_item` | Combined plans (`combine_items = 1`) |
| Production Plan Item Reference | Production Plan Item | `item_reference` = combined row's `sales_order_item`, same `parent` (combined row has empty `sales_order`) | Same rule as `production_plan.add_pp_ref` / `get_planned_qty_by_order_row` |
| Production Plan Item | Work Order | `Work Order.production_plan_item` | Consolidated WOs are split by the line's share |
| Production Plan Item | Production Plan Sub Assembly Item | `production_plan_item` | Sub-assemblies, `type_of_manufacturing` |
| Production Plan Sub Assembly Item | Work Order | `Work Order.production_plan_sub_assembly_item` | |
| Production Plan | Material Request Item | `production_plan` | Plan's MRs (status shown) |
| Sales Order Item | Work Order | `Work Order.sales_order_item` | Direct Work Orders without a plan |
| Work Order | BOM | `bom_no` | Historical WO BOM is kept (never replaced by the item default) |
| BOM | BOM Item / BOM Explosion Item / BOM Operation | `parent` | Explosion = standard multi-level explosion |
| Work Order | Work Order Item | `parent` | `required_qty`, `transferred_qty`, `consumed_qty` (respects multi-level / alternatives) |
| Work Order | Work Order Operation | `parent` | Row `name` is the operation row ID |
| Work Order Operation | Job Card | `Job Card.operation_id` = operation row `name` | Falls back to (work_order, operation) only when `operation_id` is empty |
| Job Card | Job Card Time Log | `parent` | `from_time`, `to_time`, `completed_qty`, `employee` |
| Work Order | Stock Entry (Manufacture) | `Stock Entry.work_order`, `Stock Entry Detail.is_finished_item = 1` | Finished batches via `serial_and_batch_bundle` → Serial and Batch Entry |
| Material Request Item | Purchase Order Item | `material_request_item` | Used to link a PO line to its SO line / plan |
| Purchase Order Item | Purchase Receipt Item | `purchase_order` (+ `item_code`) | Returns (`is_return = 1`) excluded; `rejected_qty` shown |
| Purchase Order | Purchase Invoice Item (Update Stock) | `purchase_order` with `Purchase Invoice.update_stock = 1` | Counted as receipts |
| Subcontracting Order Item | (supply) | `item_code`, pending = (`qty` − `received_qty`) × `conversion_factor` | Incoming supply of the finished part |
| Sales Order Item | Delivery Note Item | `so_detail` | Returns excluded |
| Item + Warehouse | Bin | `item_code`, `warehouse` | `actual_qty` = physical; `projected_qty` shown for reference only |
| Voucher | Stock Reservation Entry | `voucher_type`, `voucher_no`, `voucher_detail_no` | Outstanding = reserved − delivered − consumed − transferred |
| Job Card | Quality Inspection | `reference_type = Job Card`, `reference_name` | Draft QI = inspection pending |
| Workstation | Workstation Working Hour / Holiday List / Downtime Entry | `parent` / `holiday_list` / `workstation` | Capacity and shop-floor activity |

## 2. flowcon chain (this site's main flow)

| From | To | Link used |
|---|---|---|
| Sales Order | Marketing WorkOrder | `order_reference`; matched to the order line by `item_code`; a single-line SO takes all its MWOs; each MWO is used once |
| Marketing WorkOrder | Production WorkOrder | `work_order_ref` (draft PWOs shown as "draft", not counted as released) |
| Marketing WorkOrder | Manufacturing Plan | `marketing_work_order` |
| Manufacturing Plan | Purchase / Subcontract / Casting items | `parent` (plans are for one BOM quantity, so they are scaled to the order quantity) |
| Marketing WorkOrder + item | flowcon Stock Reservation | (`marketing_work_order`, `item_code`); status ≠ Released |
| Marketing WorkOrder | Purchase Requisition Item | `work_order_no` |
| Purchase Order | Marketing WorkOrder | `Purchase Order Work Order.work_order_no` (one MWO = owner) |
| Marketing WorkOrder | TS Quality Checking | `order_reference` |

## 3. Page column → source

| Column / value | Source | Recorded or calculated |
|---|---|---|
| Sales Order, line, date, customer, item, qty, committed date | Sales Order / Sales Order Item | Recorded |
| Planned qty | Production Plan Item share / Marketing WorkOrder qty | Recorded (share calculated for combined plans) |
| Work Order qty, produced | Work Order (`qty`, `produced_qty`) × line share | Recorded |
| Delivered, pending delivery | Delivery Note Item | Recorded |
| FG stock / FG reserved / FG available | Bin / Stock Reservation Entry (Sales Order) | Recorded / derived |
| BOM + source | Work Order → Production Plan → Sales Order Item → Marketing WorkOrder → Item default | Selected by priority |
| Materials | flowcon plan rows → Work Order Items → BOM explosion | Recorded requirement |
| Reserved (this / other orders) | flowcon Stock Reservation + Stock Reservation Entry (outstanding) | Recorded |
| Allocated to earlier orders, usable, shortage, incoming | Planning allocation by priority | **Calculated** (labelled simulated) |
| Procurement status, available-by date | MR / Requisition / PO / receipts + lead times | Dates **estimated** unless PO date |
| Operations, Job Cards, employees, batches | Work Order Operation, Job Card, Time Log, Stock Entry | Recorded; processing qty and remaining minutes derived |
| Planned operations (no Work Order) | BOM Operation (Routing copied into the BOM) | Planned |
| Production start / done, expected delivery, variance, risk, confidence | Finite-capacity schedule + Assumptions | **Calculated** |
| Shop-floor activity, output, target, utilisation | Job Card Time Log, Workstation status, Downtime Entry, Shift Type | Derived from ERPNext records (not telemetry) |
| Alert acknowledgement | Manufacturing Alert (custom) | Recorded |

## 4. Custom fields / DocTypes

| Object | Why | Alternatives considered |
|---|---|---|
| **DocType "Manufacturing Alert"** (module Manufacture) | Alerts are derived on the fly; ERPNext has no place to store who acknowledged or resolved an alert, and when | ToDo / Comment: not queryable by alert key |
| No custom fields | Every link above already exists in v16 or flowcon | — |

Not added: production-line and shift masters. v16 **Plant Floor** (on Workstation) is used as the production line, and HRMS **Shift Type** as the shift.

## 5. Version notes
- `Production Plan Item Reference`, `Job Card.operation_id`, `Workstation.status`, `Plant Floor` and Stock Reservation for Work Orders / Production Plans are v15+/v16 features.
- In v16, Work Order Operation `time_in_mins` is the total for the Work Order quantity. BOM Operation time is per BOM quantity, per batch (operation "create job card based on batch size" or "cost per BOM qty"), or fixed (`fixed_time`). The same rule is used for planned operations.
- Stock Reservation is **disabled** on this site (`Stock Settings.enable_stock_reservation = 0`). The integration reads entries when they exist, and the reserve / unreserve action opens the standard Sales Order screen.
