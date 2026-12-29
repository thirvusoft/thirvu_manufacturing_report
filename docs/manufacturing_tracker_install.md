# Installation & Migration — Sales Order Manufacturing Tracker

Requirements: Frappe / ERPNext **v16**. HRMS is optional (Shift Types). flowcon is optional (its flow is used when installed).

## Install on a site
```bash
cd ~/<bench>
bench get-app manufacture <repo-url>          # if not already in apps/
bench --site <site> install-app thirvu_manufacturing_report    # first time only
bench --site <site> migrate                    # creates the page + "Manufacturing Alert" DocType
bench build --app thirvu_manufacturing_report                  # needs Node 24 (nvm use 24)
bench --site <site> clear-cache
```
Open **/app/so-manufacturing-tracker**. Roles with access: System Manager, Manufacturing Manager / User, Sales Manager / User, Purchase Manager, Stock Manager (set in the page JSON).

## Update (after pulling new code)
```bash
bench --site <site> migrate && bench build --app thirvu_manufacturing_report && bench --site <site> clear-cache
```
Without `migrate`, a single DocType or page can be reloaded:
```bash
bench --site <site> reload-doc manufacture doctype manufacturing_alert
bench --site <site> reload-doc manufacture page so_manufacturing_tracker
```
When `public/css/manufacture.css` changes, raise the `?v=` number in `hooks.py` (`app_include_css`) so browsers fetch the new file.

## Recommended configuration (makes forecasts accurate)
| Setting | Where | Effect |
|---|---|---|
| Item → Lead Time in days | Item | Replaces the default purchase lead time |
| Company → Default Holiday List, Workstation → Holiday List | Company / Workstation | Non-working days |
| Workstation → Working Hours, Production Capacity, Plant Floor | Workstation | Capacity and production lines |
| BOM operations / Routing | BOM | Operation-based forecasts |
| Manufacturing Settings → Enable Operations & Job Cards | Manufacturing Settings | Job Cards (enabled on this site on 10 Dec 2026) |
| Stock Settings → Enable Stock Reservation | Stock Settings | Real reservations instead of planning allocation only (currently **off**; a business decision) |
| HRMS Shift Types | HR | Shift windows on the shop floor |

## Sample data (optional, test sites)
```bash
bench --site <site> execute thirvu_manufacturing_report.sample_flow.create_masters
bench --site <site> execute thirvu_manufacturing_report.sample_flow.create_transactions
bench --site <site> execute thirvu_manufacturing_report.sample_flow.create_production_plan_sample
```
All sample documents are named **SAMPLE-…** or use the SAMPLE customer and supplier.

## Verify
```bash
bench --site <site> execute thirvu_manufacturing_report.tests.test_manufacturing_tracker.run
```
Expected: every check `PASS`, `0 problem(s)`.

## Uninstall
`bench --site <site> uninstall-app thirvu_manufacturing_report` removes the page and the Manufacturing Alert DocType. No standard documents are changed by this app.
