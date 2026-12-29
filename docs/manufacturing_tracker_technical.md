# Sales Order Manufacturing Tracker — Technical Documentation

Page: `/app/so-manufacturing-tracker` (Desk Page `so-manufacturing-tracker`, module **Manufacture**, app `manufacture`).
It's a read-only monitoring interface. It never writes to ERPNext documents. The only writes are alert acknowledgements, which go to the custom **Manufacturing Alert** DocType.

## 1. Code layout
```
apps/thirvu_manufacturing_report/manufacture/
  manufacture/page/so_manufacturing_tracker/
    so_manufacturing_tracker.json   page definition + roles
    so_manufacturing_tracker.py     orchestration + whitelisted APIs
    so_manufacturing_tracker.js     UI (orders view, popup, drawers, shop floor, live updates)
    so_manufacturing_tracker.css    styles
  manufacture/doctype/manufacturing_alert/   alert acknowledgement records
  services/
    document_mapping.py    Production Plan links + shares, BOM priority, BOM explosion, Stock Reservation Entries,
                           FG batches, subcontracting supply, Purchase Invoice receipts
    operation_tracking.py  Work Order operations + Job Cards (by operation row) + time logs; BOM/Routing planned operations
    capacity_planning.py   finite-capacity scheduler per workstation and day
    shop_floor.py          workstation activity, output, targets, alerts, acknowledgement
  tests/test_manufacturing_tracker.py   read-only reconciliation / invariant tests
  public/css/manufacture.css            (unrelated) Sales Order parts-table fix
  sample_flow.py                        sample data generators (SAMPLE-… documents)
docs/                                   this documentation
```

## 2. Whitelisted APIs (`thirvu_manufacturing_report.manufacture.page.so_manufacturing_tracker.so_manufacturing_tracker.*`)
| Method | Purpose | Permission |
|---|---|---|
| `get_tracker_data(settings)` | All open order lines with materials, operations, schedule, forecast, indicators | Sales Order read; rows filtered with `frappe.get_list` (user permissions / company restrictions) |
| `get_doc_summary(doctype, name)` | Drawer view of any linked document | `has_permission(doctype, read, doc)` |
| `get_bom_tree(bom, qty)` | Multi-level BOM with stock and make/buy type | BOM read |
| `get_shop_floor()` | Workstations, activity, output, alerts | Job Card read |
| `update_alert(alert_key, action, remarks)` | acknowledge / resolve / reopen | Manufacturing Alert write |

Responses carry document names, quantities, statuses, `generated_at`, `stock_reservation_enabled` and `restricted_lines`.

## 3. Calculation pipeline (`get_tracker_data`)
1. **Load** (one query per document type, no queries inside loops): order lines, flowcon chain, Production Plans, Work Orders (direct, from plans, and other open WOs), operations / Job Cards, BOM explosion for unplanned lines, reservations, Bins, POs / MRs / receipts / subcontracting, QC, Delivery Notes.
2. **Build rows**:
   - materials come from the flowcon plan, then Work Order Items, then the BOM explosion
   - operations come from the Work Order, then the BOM / Routing
   - quantities are split by the line's share of consolidated documents
3. **Rank:** oldest order first (default) or earliest committed date.
4. **Allocate:**
   1. protected first: reservations (outstanding), QC-accepted, waiting-for-transfer and WIP quantities
   2. free physical stock goes by priority
   3. open PO / Subcontracting Order quantity goes first to lines linked by a real document link (PO item `sales_order_item` / `production_plan`, MR item link, flowcon MWO), then by priority
   - Each quantity is allocated once. Material Requests are never supply. The whole site takes part, even when filters or permissions hide lines.
5. **Indicators:** manufacturing status (15 values), material state, procurement, operation status, readiness, maximum buildable qty.
6. **Schedule** (`capacity_planning`):
   - other open Work Orders are booked first, then lines in production, then the rest by priority
   - each operation's remaining minutes are booked per workstation-day up to machines × working minutes
   - operations with the same Sequence ID run in parallel
   - consolidated WOs are booked once
   - lines with no operations anywhere use the "manufacturing days" assumption on an assumed lane
7. **Forecast:**
   - production done → QC → packing → dispatch → transport
   - QC / packing days are skipped when the routing already contains inspection / packing operations
   - risk compares against the committed date; confidence comes from how many dates are estimates
8. **Action required:** the first applicable blocker, with department, document, resolution date and next step.

## 4. Assumptions (browser-side "Assumptions" dialog; used only where the site has no value)
| Setting | Default | Used when |
|---|---|---|
| Purchase / casting / subcontract lead time | 14 / 30 / 21 days | Item has no `lead_time_days` |
| Requisition → PO | 3 days | Material not on any PO |
| Overdue PO buffer | 3 days | PO past its schedule date |
| QC / transfer after receipt | 1 day | Received but not usable |
| Manufacturing days | 10 | Line with no operations anywhere |
| Lines at once | 3 | Assumed lane capacity |
| QC / packing / dispatch / transport | 1 / 1 / 1 / 0 days | After production (0 transport = dispatch readiness) |
| Working minutes per day | 480 | Workstation has no working hours |
| Non-working days | Workstation / company holiday list, else Sundays | — |

## 5. Shop floor and real time
- **Activity** comes from Workstation status (Problem → Breakdown, Maintenance, Setup, Off → Offline), open Downtime Entries, running time logs, paused Job Cards and queues. It's labelled as ERPNext-derived, and no machine telemetry is used. A machine or IoT source would plug in as a separate integration that sets Workstation status or writes Downtime Entries. The page never sends machine commands.
- **Output** is today's completed quantity from time logs per operation (not finished goods). **Target** = elapsed working minutes × machines ÷ routing minutes per unit. **Utilisation** = logged minutes ÷ available minutes.
- **Alerts:** Job Card paused, upcoming operation, operation delayed, Work Order overdue, material unavailable before start, breakdown, maintenance, below target, scheduling conflict, inspection pending. Each has a stable key. Acknowledge / resolve / reopen is stored with user and timestamp.
- **Live updates:** Frappe Realtime `list_update` for Job Card, Work Order, Stock Entry, Workstation, Downtime Entry, receipts, Delivery Notes and Sales Orders (debounced). Polling every 60 s is the fallback (`localStorage.somt_poll`). There's a pause button, last-updated time, connection dot and stale marker.

## 6. Performance
- On this site: about 0.5–0.8 s for 28 lines, and about 0.3 s for the shop floor.
- All loads are bulk queries. Row details are computed with the main payload, because the global allocation needs every line anyway. Paging (50 lines) and grouping happen in the browser.
- For large volumes, cache `get_tracker_data` per user for a short time (invalidated by the same realtime events), or move details to a per-row call. Neither is needed at current volume.

## 7. Tests
`bench --site <site> execute thirvu_manufacturing_report.tests.test_manufacturing_tracker.run` reconciles the page with the database:
- rows vs open SO lines
- quantities vs Delivery Notes
- no double allocation of stock / PO / SCO quantity
- material arithmetic vs Bin
- operations vs Work Order Operation and submitted Job Cards
- plan / WO shares add up to 1
- no cancelled documents
- valid statuses and dates
- workstation capacity never exceeded
- shop-floor sanity

All checks are read-only. Unit-test form: `bench --site <test-site> run-tests --module thirvu_manufacturing_report.tests.test_manufacturing_tracker`.

## 8. Known limits
- Parallel operations are only recognised through equal Sequence IDs. Without them, operations are treated as sequential (the conservative choice).
- Supplier-specific lead time isn't a standard field. Only `Item.lead_time_days` is used.
- Shift targets use routing standard time. There's no separate target master.
- Production / line output isn't added across stages.
