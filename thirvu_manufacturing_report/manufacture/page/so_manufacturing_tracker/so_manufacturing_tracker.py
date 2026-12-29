"""Sales Order Manufacturing Tracker (Manufacturing Control Centre) — read-only data service.

One row per open Sales Order Item (tracked by the Sales Order Item row ID, never by item code alone),
built from the live documents on the site. Two manufacturing flows are supported side by side:

  Standard ERPNext                                   flowcon (this site)
  Sales Order Item                                   Sales Order Item
    -> Production Plan Item / Item Reference           -> Marketing WorkOrder (order_reference)
    -> Work Order (+ Operations, Job Cards)             -> Production WorkOrder
    -> Work Order Item / BOM Explosion                 -> Manufacturing Plan (purchase/casting/subcontract)
    -> Stock Reservation Entry                         -> flowcon Stock Reservation
  shared: Bin, Material Request, Purchase Order, Purchase Receipt / Invoice, Subcontracting Order,
          Quality Inspection / TS Quality Checking, Delivery Note

Nothing here writes to the database. Values from documents are returned as recorded; three things
are calculated and always labelled as such on the page:
  1. Planning allocation — free stock and open supply shared by priority (real reservations protected).
  2. Finite-capacity schedule — remaining operation time per workstation (services.capacity_planning).
  3. Delivery forecast — production done + QC + packing + dispatch (+ transport).

Reusable logic lives in thirvu_manufacturing_report.services.*; see docs/manufacturing_tracker_field_mapping.md.
"""

import json
import math

import frappe
from frappe.utils import add_days, cint, date_diff, flt, getdate, nowdate

from thirvu_manufacturing_report.services import capacity_planning as cap
from thirvu_manufacturing_report.services import document_mapping as dm
from thirvu_manufacturing_report.services import operation_tracking as optrack

DEFAULT_SETTINGS = {
	"purchase_lead_days": 14,  # bought-out items without an item lead time
	"casting_lead_days": 30,  # castings without an item lead time
	"subcontract_lead_days": 21,  # subcontracted parts without an item lead time
	"request_processing_days": 3,  # requisition -> purchase order, when no PO exists yet
	"overdue_po_buffer_days": 3,  # extra wait assumed for a PO already past its due date
	"transfer_days": 1,  # received in another warehouse / QC pending -> usable
	"mfg_days": 10,  # manufacturing time for a line with no operations anywhere (working days)
	"qc_days": 1,  # final inspection (working days) — skipped if the routing has an inspection step
	"packing_days": 1,  # packing (working days) — skipped if the routing has a packing step
	"dispatch_days": 1,  # dispatch preparation (working days)
	"transport_days": 0,  # 0 = unknown: customer delivery is shown as dispatch readiness
	"parallel_jobs": 3,  # lines without operations that can be manufactured at the same time
	"at_risk_days": 3,  # finishing within this many days of commitment = At risk
	"priority": "order_date",  # order_date | delivery_date
}

TRANSFER_STATUSES = {"Received in Different Warehouse", "Needs Transfer", "Received"}
OPEN_PO_EXCLUDED = ("Closed", "Completed", "Delivered", "On Hold")
OPEN_MR_EXCLUDED = ("Stopped", "Cancelled", "Ordered", "Received", "Transferred", "Issued", "Manufactured")
OPEN_WO_STATUSES = ("Not Started", "In Process")
RESTRICTED = "Restricted order"


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------


def _json(raw):
	if not raw:
		return {}
	return json.loads(raw) if isinstance(raw, str) else raw


def _settings(raw):
	s = dict(DEFAULT_SETTINGS)
	for k, v in _json(raw).items():
		if k in s:
			s[k] = v if k == "priority" else max(cint(v), 0)
	s["parallel_jobs"] = max(cint(s["parallel_jobs"]), 1)
	return s


def _has(doctype):
	return frappe.db.table_exists(doctype)


def _ds(d):
	return str(d) if d else None


def _fmt(d):
	return getdate(d).strftime("%d %b %Y") if d else "—"


class WorkCalendar:
	"""Company calendar for after-production steps (QC, packing, dispatch, transport):
	the company's default Holiday List, else Sundays."""

	def __init__(self, companies):
		self.holidays = set()
		self.has_list = False
		for company in companies:
			hl = frappe.db.get_value("Company", company, "default_holiday_list")
			if hl:
				self.has_list = True
				for d in frappe.get_all("Holiday", filters={"parent": hl}, pluck="holiday_date"):
					self.holidays.add(getdate(d))

	def working(self, d):
		if self.has_list:
			return d not in self.holidays
		return d.weekday() != 6

	def next_working(self, d):
		d = getdate(d)
		while not self.working(d):
			d = add_days(d, 1)
		return d

	def add(self, d, days):
		"""Date after `days` working days (fractions round up). add(d, 0) = d moved to a working day."""
		d = self.next_working(d)
		n = math.ceil(flt(days) - 1e-9)
		while n > 0:
			d = add_days(d, 1)
			if self.working(d):
				n -= 1
		return d


# --------------------------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------------------------


@frappe.whitelist()
def get_tracker_data(settings=None):
	frappe.has_permission("Sales Order", "read", throw=True)
	s = _settings(settings)
	today = getdate(nowdate())

	so_items = frappe.db.sql(
		"""
		select so.name as sales_order, so.company, so.customer, so.customer_name,
			so.transaction_date, so.delivery_date as so_delivery_date, so.status as so_status,
			soi.name as so_item, soi.idx, soi.item_code, soi.item_name, soi.item_group, soi.qty, soi.uom,
			soi.stock_qty, soi.stock_uom, soi.conversion_factor, soi.bom_no, soi.delivery_date,
			soi.delivered_qty, soi.produced_qty, soi.work_order_qty, soi.production_plan_qty, soi.warehouse
		from `tabSales Order Item` soi
		join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.status not in ('Closed', 'Cancelled')
		order by so.transaction_date, so.name, soi.idx
		""",
		as_dict=True,
	)
	companies = sorted({r.company for r in so_items})
	base = {"settings": s, "today": str(today), "companies": companies, "generated_at": str(frappe.utils.now_datetime())}
	if not so_items:
		return dict(base, rows=[], holiday_list=False, stock_reservation_enabled=False)

	sales_orders = list({r.sales_order for r in so_items})
	# Every open order takes part in allocation and capacity (even ones this user cannot see), but
	# only permitted orders are returned; others appear only as an aggregate "Restricted order".
	permitted = set(frappe.get_list("Sales Order", filters={"name": ["in", sales_orders]}, pluck="name", limit_page_length=0))

	cal = WorkCalendar(companies)
	ctx = _load_context(sales_orders, so_items, s)
	rows = [_build_row(r, ctx, s, today) for r in so_items]

	_rank(rows, s)
	_allocate(rows, ctx, s, today)
	for row in rows:
		_summarise(row, ctx, s)
	_schedule(rows, ctx, s, today, cal)
	for row in rows:
		_finalise(row, s, today, cal)

	orders = {}
	for row in rows:
		o = orders.setdefault(row["sales_order"], {"lines": 0, "expected": None, "unknown": False})
		o["lines"] += 1
		if row["risk"] == "Delivered":
			continue
		if not row["expected_delivery"]:
			o["unknown"] = True
		elif not o["expected"] or row["expected_delivery"] > o["expected"]:
			o["expected"] = row["expected_delivery"]
	for row in rows:
		o = orders[row["sales_order"]]
		row["order_complete"] = None if o["unknown"] else o["expected"]
		row["order_lines"] = o["lines"]
		for k in ("_lines", "_wo_objs"):
			row.pop(k, None)

	restricted = {r["id"] for r in rows if r["sales_order"] not in permitted}
	if restricted:
		_mask_restricted(rows, restricted)
	return dict(
		base,
		rows=[r for r in rows if r["id"] not in restricted],
		restricted_lines=len(restricted),
		holiday_list=cal.has_list,
		stock_reservation_enabled=ctx.sre.enabled,
	)


def _mask_restricted(rows, restricted_ids):
	names = {r["sales_order"] for r in rows if r["id"] in restricted_ids}
	for r in rows:
		for m in r.get("materials", []):
			for e in m["earlier"]:
				if e["so_item"] in restricted_ids:
					e.update(sales_order=RESTRICTED, customer="", mwo=None, committed=None, order_date=None)
		for a in r.get("ahead", []):
			if a["sales_order"] in names:
				a.update(sales_order=RESTRICTED, customer="", item_code="", committed=None)


@frappe.whitelist()
def get_doc_summary(doctype, name):
	"""Compact read-only view of any linked document for the side drawer."""
	if not frappe.has_permission(doctype, "read", doc=name):
		frappe.throw(frappe._("Not permitted to read {0} {1}").format(doctype, name), frappe.PermissionError)
	doc = frappe.get_doc(doctype, name)
	meta = frappe.get_meta(doctype)
	skip = {"naming_series", "amended_from", "company_gstin", "supplier_gstin", "billing_address_gstin"}
	fields = []
	for df in meta.fields:
		noisy = df.fieldname.startswith("base_") or any(k in df.fieldname for k in ("currency", "conversion_rate", "price_list", "in_words", "exchange_rate", "rounding", "rounded"))
		if df.fieldtype in ("Data", "Link", "Date", "Datetime", "Select", "Float", "Currency", "Int", "Percent", "Dynamic Link") and not df.hidden and not noisy and df.fieldname not in skip:
			v = doc.get(df.fieldname)
			if v not in (None, "", 0):
				fields.append({"label": df.label or df.fieldname, "value": _ds(v) if not isinstance(v, (int, float)) else v, "type": df.fieldtype})
		if len(fields) >= 18:
			break

	items, table = [], None
	for df in meta.get_table_fields():
		if (doc.get(df.fieldname) or []) and frappe.get_meta(df.options).has_field("item_code"):
			table = df
			break
	if not table and doctype == "Job Card" and doc.get("time_logs"):
		table = meta.get_field("time_logs")
	if table:
		cmeta = frappe.get_meta(table.options)
		cols = [c for c in ("item_code", "item_name", "operation", "from_time", "to_time", "time_in_mins", "completed_qty", "employee", "qty", "for_quantity", "required_qty", "requested_qty", "ordered_qty", "received_qty", "uom", "schedule_date", "warehouse", "status") if cmeta.has_field(c)]
		for r in doc.get(table.fieldname)[:60]:
			items.append({c: (_ds(r.get(c)) if (c.endswith("date") or c.endswith("time")) else r.get(c)) for c in cols})
		table = {"label": table.label, "columns": cols}

	return {
		"doctype": doctype,
		"name": name,
		"docstatus": doc.docstatus,
		"status": doc.get("status"),
		"fields": fields,
		"table": table,
		"items": items,
		"route": f"/app/{frappe.scrub(doctype).replace('_', '-')}/{name}",
	}


@frappe.whitelist()
def get_bom_tree(bom, qty=1):
	"""Multi-level BOM for `qty` finished units, with live stock and how each part is made."""
	frappe.has_permission("BOM", "read", throw=True)
	nodes = {"count": 0}
	stock = {}

	def walk(bom_name, multiplier, depth, seen):
		bom_qty = flt(frappe.db.get_value("BOM", bom_name, "quantity")) or 1
		rows = frappe.get_all(
			"BOM Item",
			filters={"parent": bom_name, "parenttype": "BOM"},
			fields=["item_code", "item_name", "stock_qty", "stock_uom", "bom_no", "idx", "do_not_explode"],
			order_by="idx asc",
		)
		out = []
		for r in rows:
			nodes["count"] += 1
			if nodes["count"] > 3000:
				break
			q = flt(r.stock_qty) / bom_qty * multiplier
			node = {"item_code": r.item_code, "item_name": r.item_name, "qty": q, "uom": r.stock_uom, "bom": r.bom_no, "children": []}
			stock.setdefault(r.item_code, 0)
			if r.bom_no and depth < 8 and r.bom_no not in seen and not r.do_not_explode:
				node["children"] = walk(r.bom_no, q, depth + 1, seen | {r.bom_no})
			out.append(node)
		return out

	tree = walk(bom, flt(qty) or 1, 0, {bom})
	types = {}
	if stock:
		for b in frappe.db.sql("select item_code, sum(actual_qty) qty from `tabBin` where item_code in %(items)s group by item_code", {"items": list(stock)}, as_dict=True):
			stock[b.item_code] = flt(b.qty)
		for it in frappe.get_all("Item", filters={"name": ["in", list(stock)]}, fields=["name", "is_sub_contracted_item", "default_bom", "is_purchase_item"]):
			types[it.name] = "Subcontracting" if it.is_sub_contracted_item else ("In-House" if it.default_bom else "Purchase")
	ops = frappe.get_all("BOM Operation", filters={"parent": bom, "parenttype": "BOM"}, fields=["operation", "workstation", "time_in_mins", "sequence_id"], order_by="idx asc")
	return {"bom": bom, "qty": flt(qty), "tree": tree, "stock": stock, "types": types, "operations": ops, "truncated": nodes["count"] > 3000}


# --------------------------------------------------------------------------------------------
# data loading
# --------------------------------------------------------------------------------------------


def _load_context(sales_orders, so_items, s):
	ctx = frappe._dict(
		mwo_by_so={}, pwo={}, plan={}, lines={}, fsr={}, claims={}, po_items={}, pos={}, qc={}, wo_lines={},
		item_lead={}, dn={}, bins={}, erp_reserved={}, open_po={}, receipts={}, mr={}, preq={}, fg_stock={},
		po_owners={}, bom_lines={}, planned_ops={}, wo_ops={}, batches={},
	)
	so_item_names = [r.so_item for r in so_items]

	# --- flowcon order chain ---------------------------------------------------------------
	mwos = []
	if _has("Marketing WorkOrder"):
		mwos = frappe.get_all(
			"Marketing WorkOrder",
			filters={"docstatus": 1, "order_reference": ["in", sales_orders]},
			fields=["name", "order_reference", "item_code", "qty", "date", "delivery_date", "bom", "work_order_no", "is_spare"],
			order_by="date asc, name asc",
		)
	for m in mwos:
		ctx.mwo_by_so.setdefault(m.order_reference, []).append(m)
	mwo_names = [m.name for m in mwos]

	if mwo_names and _has("Production WorkOrder"):
		for p in frappe.get_all(
			"Production WorkOrder", filters={"docstatus": ["<", 2], "work_order_ref": ["in", mwo_names]},
			fields=["name", "work_order_ref", "reference_date", "creation", "docstatus"], order_by="creation asc",
		):
			ctx.pwo.setdefault(p.work_order_ref, []).append(p)

	plans = []
	if mwo_names and _has("Manufacturing Plan"):
		plans = frappe.get_all(
			"Manufacturing Plan", filters={"marketing_work_order": ["in", mwo_names]},
			fields=["name", "marketing_work_order", "production_status", "bom_status", "warehouse", "last_synced_on", "production_workorder", "finished_good_qty"],
		)
	for p in plans:
		ctx.plan[p.marketing_work_order] = p
	plan_to_mwo = {p.name: p.marketing_work_order for p in plans}
	if plans:
		common = ["parent", "idx", "item_code", "item_name", "item_group", "uom", "required_qty", "reserved_qty", "pending_qty", "qc_accepted_qty", "remarks"]
		specs = [
			("Manufacturing Plan Purchase Item", "Purchase", "procurement_status", ["stock_warehouse"]),
			("Manufacturing Plan Subcontract Item", "Subcontract", "subcontract_status", ["supplier", "purchase_order", "subcontracting_order", "order_mode", "received_in_warehouse"]),
			("Manufacturing Plan Casting Item", "Casting", "planning_status", ["purchase_order", "received_in_warehouse"]),
		]
		for dt, kind, status_field, extra in specs:
			if not _has(dt):
				continue
			for r in frappe.get_all(dt, filters={"parent": ["in", list(plan_to_mwo)], "parenttype": "Manufacturing Plan"}, fields=common + [status_field] + extra, order_by="idx asc"):
				r.kind = kind
				r.source_status = r.get(status_field) or "Not Started"
				ctx.lines.setdefault(plan_to_mwo[r.parent], []).append(r)

	# Marketing WorkOrders are matched to Sales Order lines by item; a Sales Order with a single
	# line takes any of its Marketing WorkOrders. Each MWO is used by one line only.
	ctx.mwo_for_item = {}
	lines_by_so = {}
	for r in so_items:
		lines_by_so.setdefault(r.sales_order, []).append(r)
	for so, lines in lines_by_so.items():
		pool = list(ctx.mwo_by_so.get(so, []))
		for line in lines:
			hit = [m for m in pool if m.item_code == line.item_code]
			for m in hit:
				pool.remove(m)
			ctx.mwo_for_item[line.so_item] = hit
		if len(lines) == 1 and pool:
			ctx.mwo_for_item[lines[0].so_item].extend(pool)

	# --- standard chain: Production Plans and Work Orders ----------------------------------
	ctx.pp = dm.load_production_plans(so_item_names)
	combined_ppis = {link["plan_item"] for ls in ctx.pp.links.values() for link in ls if link["factor"] < 0.9999}
	wo_fields = ["name", "sales_order", "sales_order_item", "production_item", "qty", "produced_qty", "process_loss_qty",
		"material_transferred_for_manufacturing", "status", "planned_start_date", "planned_end_date", "actual_start_date",
		"actual_end_date", "expected_delivery_date", "bom_no", "production_plan", "production_plan_item", "skip_transfer",
		"source_warehouse", "wip_warehouse", "fg_warehouse", "use_multi_level_bom", "has_batch_no"]
	wos = frappe.get_all("Work Order", filters={"docstatus": 1, "sales_order": ["in", sales_orders]}, fields=wo_fields)
	plan_item_names = list(ctx.pp.plan_items)
	if plan_item_names:
		known = {w.name for w in wos}
		wos += [w for w in frappe.get_all("Work Order", filters={"docstatus": 1, "production_plan_item": ["in", plan_item_names]}, fields=wo_fields) if w.name not in known]
	so_item_set = set(so_item_names)
	for w in wos:
		if w.production_plan_item and w.production_plan_item in combined_ppis:
			# consolidated Work Order: each order line owns its referenced share
			for so_item, links in ctx.pp.links.items():
				for link in links:
					if link["plan_item"] == w.production_plan_item:
						ctx.wo_lines.setdefault(so_item, []).append((w, link["factor"]))
		elif w.sales_order_item in so_item_set:
			ctx.wo_lines.setdefault(w.sales_order_item, []).append((w, 1.0))
		elif w.production_plan_item:
			for so_item, links in ctx.pp.links.items():
				for link in links:
					if link["plan_item"] == w.production_plan_item:
						ctx.wo_lines.setdefault(so_item, []).append((w, link["factor"]))
		else:
			for r in so_items:
				if r.sales_order == w.sales_order and r.item_code == w.production_item:
					ctx.wo_lines.setdefault(r.so_item, []).append((w, 1.0))
					break
	tracked = {w.name: w for w in wos}
	ctx.wo_ops = optrack.load_work_order_operations(tracked)
	ctx.batches = dm.load_fg_batches(list(tracked))

	ctx.wo_items = {}
	if tracked:
		for wi in frappe.get_all(
			"Work Order Item", filters={"parent": ["in", list(tracked)], "parenttype": "Work Order"},
			fields=["parent", "idx", "item_code", "item_name", "stock_uom", "required_qty", "transferred_qty", "consumed_qty", "source_warehouse"],
			order_by="idx asc",
		):
			ctx.wo_items.setdefault(wi.parent, []).append(wi)

	# commitments of open Work Orders that belong to no tracked order line (make-to-stock etc.)
	other = {w.name: w for w in frappe.get_all("Work Order", filters={"docstatus": 1, "status": ["in", OPEN_WO_STATUSES], "name": ["not in", list(tracked) or [""]]}, fields=["name", "qty", "planned_start_date", "production_item"])}
	ctx.other_wo = other
	ctx.other_wo_ops = optrack.load_work_order_operations(other) if other else {}

	# --- BOM selection + requirements for lines with no Work Order and no flowcon plan -----
	ctx.default_bom = dm.default_boms({r.item_code for r in so_items})
	ctx.fg_purchase = set(frappe.get_all("Item", filters={"name": ["in", list({r.item_code for r in so_items})], "is_purchase_item": 1}, pluck="name"))
	boms_qty, ops_qty = {}, {}
	ctx.line_bom = {}
	for r in so_items:
		links = ctx.wo_lines.get(r.so_item, [])
		line_wos = [{"name": w.name, "bom_no": w.bom_no} for w, _ in links]
		plan_rows = [{"plan": ctx.pp.plan_items[l["plan_item"]].parent, "bom": ctx.pp.plan_items[l["plan_item"]].bom_no} for l in ctx.pp.links.get(r.so_item, []) if l["plan_item"] in ctx.pp.plan_items]
		mwos = ctx.mwo_for_item.get(r.so_item, [])
		bom, source, all_boms = dm.select_bom(line_wos, plan_rows, r.bom_no, mwos[0].bom if mwos else None, ctx.default_bom.get(r.item_code))
		ctx.line_bom[r.so_item] = (bom, source, all_boms)
		has_flowcon = any(m.name in ctx.plan for m in mwos)
		pending = max(flt(r.stock_qty or r.qty) - flt(r.produced_qty), 0)
		if not links and not has_flowcon and bom and pending > 0:
			key = (bom, pending)
			boms_qty.setdefault(key, None)
			ops_qty[r.so_item] = (bom, pending)
	# group requirements by (bom, qty) without double counting identical requests
	req = {}
	for bom, qty in boms_qty:
		req.update({(bom, qty): dm.bom_requirements({bom: qty}).get(bom, [])})
	for so_item, (bom, qty) in ops_qty.items():
		ctx.bom_lines[so_item] = req.get((bom, qty), [])
		ctx.planned_ops[so_item] = optrack.planned_operations({bom: qty}).get(bom, [])

	bom_item_codes = {x["item_code"] for ls in ctx.bom_lines.values() for x in ls}
	wo_item_codes = {wi.item_code for ws in ctx.wo_items.values() for wi in ws}
	ctx.has_bom = set(frappe.get_all("BOM", filters={"item": ["in", list(wo_item_codes | bom_item_codes) or [""]], "docstatus": 1, "is_active": 1}, pluck="item"))

	items = {l.item_code for ls in ctx.lines.values() for l in ls} | wo_item_codes | bom_item_codes
	fg_items = {r.item_code for r in so_items}

	# --- reservations ----------------------------------------------------------------------
	if _has("Stock Reservation") and items:
		for r in frappe.get_all(
			"Stock Reservation", filters={"item_code": ["in", list(items)], "status": ["!=", "Released"]},
			fields=["name", "marketing_work_order", "item_code", "warehouse", "status", "required_qty", "reserved_qty", "consumed_qty", "ordered_qty", "received_qty", "pending_transfer_qty", "supplier", "purchase_requisition", "purchase_order", "purchase_receipt"],
		):
			ctx.fsr.setdefault((r.marketing_work_order, r.item_code), r)
			ctx.claims.setdefault(r.item_code, []).append(r)
	ctx.sre = dm.load_stock_reservations(items | fg_items)
	for item, entries in ctx.sre.by_item.items():
		ctx.erp_reserved[item] = sum(flt(e.outstanding) for e in entries)

	# --- stock -----------------------------------------------------------------------------
	stock_items = list(items | fg_items)
	if stock_items:
		for b in frappe.get_all("Bin", filters={"item_code": ["in", stock_items]}, fields=["item_code", "warehouse", "actual_qty", "projected_qty"]):
			if flt(b.actual_qty) or flt(b.projected_qty):
				ctx.bins.setdefault(b.item_code, []).append({"warehouse": b.warehouse, "qty": flt(b.actual_qty), "projected": flt(b.projected_qty)})
	for it in fg_items:
		ctx.fg_stock[it] = sum(b["qty"] for b in ctx.bins.get(it, []))

	# --- procurement -----------------------------------------------------------------------
	ctx.po_owner = {}
	if items:
		po_rows = frappe.db.sql(
			"""select poi.parent, poi.item_code, poi.qty, poi.received_qty, poi.conversion_factor, poi.stock_uom,
				poi.schedule_date, poi.sales_order_item, poi.production_plan, poi.material_request_item,
				po.supplier, po.transaction_date, po.status
			from `tabPurchase Order Item` poi join `tabPurchase Order` po on po.name = poi.parent
			where po.docstatus = 1 and poi.item_code in %(items)s""",
			{"items": list(items)},
			as_dict=True,
		)
		mri_names = [p.material_request_item for p in po_rows if p.material_request_item]
		mri = {}
		if mri_names:
			for m in frappe.get_all("Material Request Item", filters={"name": ["in", mri_names]}, fields=["name", "sales_order_item", "production_plan"]):
				mri[m.name] = m
		for pi in po_rows:
			cf = flt(pi.conversion_factor) or 1
			key = (pi.parent, pi.item_code)
			agg = ctx.po_items.setdefault(key, frappe._dict(qty=0, received_qty=0, schedule_date=pi.schedule_date, supplier=pi.supplier, po_date=pi.transaction_date, status=pi.status))
			agg.qty += flt(pi.qty) * cf
			agg.received_qty += flt(pi.received_qty) * cf
			if pi.schedule_date and (not agg.schedule_date or getdate(pi.schedule_date) > getdate(agg.schedule_date)):
				agg.schedule_date = pi.schedule_date
			# a PO line belongs to an order line / plan only through a real document link
			owners = ctx.po_owners.setdefault(key, set())
			for k in (pi.sales_order_item, pi.production_plan):
				if k:
					owners.add(k)
			m = mri.get(pi.material_request_item)
			if m:
				for k in (m.sales_order_item, m.production_plan):
					if k:
						owners.add(k)
		for (po, item), agg in ctx.po_items.items():
			ctx.pos[po] = frappe._dict(name=po, supplier=agg.supplier, transaction_date=agg.po_date, status=agg.status)
			if agg.status not in OPEN_PO_EXCLUDED and agg.qty - agg.received_qty > 1e-9:
				ctx.open_po.setdefault(item, []).append(frappe._dict(po=po, doctype="Purchase Order", item_code=item, pending=agg.qty - agg.received_qty, due=agg.schedule_date, supplier=agg.supplier, po_date=agg.po_date))
		for item, chunks in dm.load_subcontracting_supply(items).items():
			for c in chunks:
				ctx.open_po.setdefault(item, []).append(frappe._dict(po=c.po, doctype="Subcontracting Order", item_code=item, pending=flt(c.pending), due=c.due, supplier=c.supplier, po_date=c.po_date))

		# PO -> Marketing WorkOrder ownership (flowcon "Work Order No" table on the PO)
		if _has("Purchase Order Work Order") and ctx.pos:
			owners = {}
			for r in frappe.get_all("Purchase Order Work Order", filters={"parent": ["in", list(ctx.pos)], "parenttype": "Purchase Order"}, fields=["parent", "work_order_no"]):
				owners.setdefault(r.parent, set()).add(r.work_order_no)
			ctx.po_owner = {k: list(v)[0] for k, v in owners.items() if len(v) == 1}

		if ctx.pos:
			for pr in frappe.db.sql(
				"""select pri.parent, pri.purchase_order, pri.item_code, pri.stock_qty, pri.rejected_qty, pri.quality_inspection, pr.posting_date
				from `tabPurchase Receipt Item` pri join `tabPurchase Receipt` pr on pr.name = pri.parent
				where pr.docstatus = 1 and pr.is_return = 0 and pri.purchase_order in %(pos)s and pri.item_code in %(items)s""",
				{"pos": list(ctx.pos), "items": list(items)},
				as_dict=True,
			):
				ctx.receipts.setdefault((pr.purchase_order, pr.item_code), []).append({"name": pr.parent, "doctype": "Purchase Receipt", "qty": flt(pr.stock_qty), "rejected": flt(pr.rejected_qty), "date": _ds(pr.posting_date)})
			for key, rows in dm.load_invoice_receipts(list(ctx.pos), items).items():
				ctx.receipts.setdefault(key, []).extend(rows)

		for m in frappe.db.sql(
			"""select mri.parent, mri.item_code, mri.stock_qty - ifnull(mri.ordered_qty, 0) * ifnull(mri.conversion_factor, 1) as pending, mri.schedule_date,
				mri.sales_order_item, mri.production_plan, mr.docstatus
			from `tabMaterial Request Item` mri join `tabMaterial Request` mr on mr.name = mri.parent
			where mr.docstatus = 1 and mr.material_request_type = 'Purchase' and mr.status not in %(ex)s and mri.item_code in %(items)s""",
			{"items": list(items), "ex": OPEN_MR_EXCLUDED},
			as_dict=True,
		):
			if flt(m.pending) > 0:
				ctx.mr.setdefault(m.item_code, []).append({"name": m.parent, "pending": flt(m.pending), "date": _ds(m.schedule_date), "for": m.sales_order_item or m.production_plan})

		if _has("Purchase Requisition Item") and mwo_names:
			for r in frappe.get_all(
				"Purchase Requisition Item", filters={"work_order_no": ["in", mwo_names], "item_code": ["in", list(items)]},
				fields=["parent", "work_order_no", "item_code", "requested_qty", "ordered_qty", "status"],
			):
				agg = ctx.preq.setdefault((r.work_order_no, r.item_code), frappe._dict(names=[], requested=0, ordered=0))
				agg.names.append(r.parent)
				agg.requested += flt(r.requested_qty)
				agg.ordered += flt(r.ordered_qty)

		for it in frappe.get_all("Item", filters={"name": ["in", list(items)], "lead_time_days": [">", 0]}, fields=["name", "lead_time_days"]):
			ctx.item_lead[it.name] = cint(it.lead_time_days)

	# --- quality ---------------------------------------------------------------------------
	if mwo_names and _has("TS Quality Checking"):
		for q in frappe.get_all(
			"TS Quality Checking", filters={"order_reference": ["in", mwo_names], "docstatus": ["<", 2]},
			fields=["name", "order_reference", "item_code", "inspection_level", "overall_status", "report_date", "docstatus"],
			order_by="creation asc",
		):
			ctx.qc.setdefault(q.order_reference, []).append(q)

	# --- deliveries ------------------------------------------------------------------------
	for d in frappe.db.sql(
		"""select dni.so_detail, max(dn.posting_date) as last_date, group_concat(distinct dn.name) as notes
		from `tabDelivery Note Item` dni join `tabDelivery Note` dn on dn.name = dni.parent
		where dn.docstatus = 1 and dn.is_return = 0 and dni.against_sales_order in %(so)s group by dni.so_detail""",
		{"so": sales_orders},
		as_dict=True,
	):
		ctx.dn[d.so_detail] = d
	return ctx


# --------------------------------------------------------------------------------------------
# per-row build (real quantities only)
# --------------------------------------------------------------------------------------------


def _blank_line(**kw):
	base = dict(item_group=None, factor=1, reserved=0, qc_accepted=0, consumed=0, own=0, transfer=0, in_wip=0,
		reservation=None, reservation_status=None, purchase_requisition=None, requested=0, purchase_order=None,
		subcontracting_order=None, supplier=None, remarks=None, alloc_stock=0.0, incoming=[], owner_keys=set())
	base.update(kw)
	base["incoming"] = []
	return frappe._dict(base)


def _flowcon_line(l, mwo, plan, row_qty, ctx):
	"""A flowcon Manufacturing Plan line scaled to the order quantity (flowcon plans for one BOM qty)."""
	plan_qty = flt(plan.finished_good_qty) or 1
	order_qty = flt(mwo.qty) or row_qty or plan_qty
	factor = order_qty / plan_qty
	req0 = flt(l.required_qty)
	req = req0 * factor
	reserved = flt(l.reserved_qty)
	qc = flt(l.qc_accepted_qty)
	fsr = ctx.fsr.get((mwo.name, l.item_code))
	consumed = flt(fsr.consumed_qty) if fsr else 0
	pending_transfer = flt(fsr.pending_transfer_qty) if fsr else 0
	have = max(req0 - flt(l.pending_qty), reserved + qc + consumed)
	if l.source_status == "Stock Reserved":
		have = max(have, req0)
	own = min(req, have)
	transfer = min(max(req - own, 0), pending_transfer)
	po = l.get("purchase_order") or (fsr.purchase_order if fsr else None)
	if po and ctx.pos.get(po) is None:
		po = None
	pr_req = ctx.preq.get((mwo.name, l.item_code))
	return _blank_line(
		source="flowcon plan", kind=l.kind, item_code=l.item_code, item_name=l.item_name, item_group=l.item_group, uom=l.uom,
		mwo=mwo.name, required=req, plan_required=req0, factor=factor, reserved=reserved, qc_accepted=qc, consumed=consumed,
		own=own, transfer=transfer, need=max(req - own - transfer, 0), source_status=l.source_status,
		reservation=fsr.name if fsr else None, reservation_status=fsr.status if fsr else None,
		purchase_requisition=(fsr.purchase_requisition if fsr else None) or (pr_req.names[0] if pr_req else None),
		requested=pr_req.requested if pr_req else 0, purchase_order=po, subcontracting_order=l.get("subcontracting_order"),
		supplier=l.get("supplier") or (fsr.supplier if fsr else None) or (ctx.pos[po].supplier if po else None), remarks=l.remarks,
	)


def _wo_line(wi, wo, factor, ctx):
	"""A Work Order required item (actual required qty, alternatives and multi-level setting respected)."""
	req = flt(wi.required_qty) * factor
	transferred = flt(wi.transferred_qty) * factor
	consumed = flt(wi.consumed_qty) * factor
	reserved = dm.reserved_for(ctx.sre, wi.item_code, "Work Order", voucher_nos={wo.name}) * factor
	own = min(req, max(transferred, consumed) + reserved)
	if wo.get("skip_transfer"):
		status = f"Consumed {consumed:g} of {req:g}" if consumed else "Issued on production"
	elif transferred >= req and req:
		status = "Transferred to WIP"
	elif transferred > 0:
		status = "Partly transferred"
	else:
		status = "Not transferred"
	return _blank_line(
		source="work order", kind="Sub-assembly" if wi.item_code in ctx.has_bom else "Purchase", item_code=wi.item_code,
		item_name=wi.item_name, uom=wi.stock_uom, mwo=wo.name, required=req, plan_required=flt(wi.required_qty), factor=factor,
		reserved=reserved, consumed=consumed, own=own, in_wip=min(max(transferred - consumed, 0), own), need=max(req - own, 0),
		source_status=status, transferred=transferred,
	)


def _bom_line(x, plan_names, so_item, ctx):
	"""Requirement estimated from the BOM explosion (no Work Order and no flowcon plan yet)."""
	reserved = dm.reserved_for(ctx.sre, x["item_code"], "Production Plan", voucher_nos=set(plan_names)) if plan_names else 0
	own = min(x["qty"], reserved)
	return _blank_line(
		source="bom", kind="Sub-assembly" if x["item_code"] in ctx.has_bom else "Purchase", item_code=x["item_code"],
		item_name=x["item_name"], uom=x["stock_uom"], mwo=so_item, required=x["qty"], plan_required=x["qty"],
		reserved=reserved, own=own, need=max(x["qty"] - own, 0), source_status="Planned from BOM",
	)


def _build_row(r, ctx, s, today):
	qty = flt(r.qty)
	mwos = ctx.mwo_for_item.get(r.so_item, [])
	mwo_names = [m.name for m in mwos]
	pwos = [p for m in mwo_names for p in ctx.pwo.get(m, [])]
	plans = [ctx.plan[m] for m in mwo_names if m in ctx.plan]
	plan_rows = dm.plan_rows_for_line(r.so_item, ctx.pp)
	plan_names = sorted({p["plan"] for p in plan_rows})
	wo_links = ctx.wo_lines.get(r.so_item, [])
	bom, bom_source, all_boms = ctx.line_bom.get(r.so_item, (None, None, []))

	lines, material_source = [], None
	for m in mwos:
		if m.name in ctx.plan:
			for l in ctx.lines.get(m.name, []):
				lines.append(_flowcon_line(l, m, ctx.plan[m.name], qty, ctx))
	if lines:
		material_source = "flowcon Manufacturing Plan"
	elif wo_links:
		for w, f in wo_links:
			for wi in ctx.wo_items.get(w.name, []):
				lines.append(_wo_line(wi, w, f, ctx))
		material_source = "Work Order required items" if lines else None
	elif ctx.bom_lines.get(r.so_item):
		lines = [_bom_line(x, plan_names, r.so_item, ctx) for x in ctx.bom_lines[r.so_item]]
		material_source = "BOM explosion (no Work Order yet)"
	owner_keys = {r.so_item, *plan_names, *mwo_names, *[w.name for w, _ in wo_links]}
	for l in lines:
		l.owner_keys = owner_keys

	qcs = [q for m in mwo_names for q in ctx.qc.get(m, [])]
	final_ok = sum(1 for q in qcs if q.inspection_level == "Final" and q.overall_status == "Accepted" and q.docstatus == 1)

	# operations: Work Order rows (with Job Cards) > BOM / Routing planned rows
	operations, op_source = [], None
	for w, f in wo_links:
		for op in ctx.wo_ops.get(w.name, []):
			operations.append(dict(op, share=round(f, 4)))
	if operations:
		op_source = "Work Order"
	elif ctx.planned_ops.get(r.so_item):
		operations = [dict(o) for o in ctx.planned_ops[r.so_item]]
		op_source = operations[0]["source"]

	produced = max(flt(r.produced_qty), sum(flt(w.produced_qty) * f for w, f in wo_links))
	delivered = flt(r.delivered_qty)
	committed = getdate(r.delivery_date or r.so_delivery_date) if (r.delivery_date or r.so_delivery_date) else None
	dn = ctx.dn.get(r.so_item)
	warehouses = sorted({x for x in [r.warehouse] + [p.warehouse for p in plans] + [w.fg_warehouse for w, _ in wo_links] if x})
	fg_reserved = dm.reserved_for(ctx.sre, r.item_code, "Sales Order", voucher_detail_nos={r.so_item})
	fg_reserved_all = ctx.erp_reserved.get(r.item_code, 0)
	planned_qty = max(flt(r.production_plan_qty), sum(p["planned"] for p in plan_rows), sum(flt(m.qty) for m in mwos))

	return {
		"id": r.so_item,
		"sales_order": r.sales_order,
		"so_item": r.so_item,
		"so_status": r.so_status,
		"idx": r.idx,
		"company": r.company,
		"customer": r.customer,
		"customer_name": r.customer_name or r.customer,
		"order_date": _ds(r.transaction_date),
		"item_code": r.item_code,
		"item_name": r.item_name,
		"item_group": r.item_group,
		"is_purchase_item": r.item_code in ctx.fg_purchase,
		"qty": qty,
		"uom": r.uom,
		"stock_qty": flt(r.stock_qty),
		"stock_uom": r.stock_uom,
		"bom": bom,
		"bom_source": bom_source,
		"boms": all_boms,
		"warehouses": warehouses,
		"planned_qty": planned_qty,
		"work_order_qty": max(flt(r.work_order_qty), sum(flt(w.qty) * f for w, f in wo_links)),
		"fg_stock": ctx.fg_stock.get(r.item_code, 0),
		"fg_reserved": fg_reserved,
		"fg_available": max(ctx.fg_stock.get(r.item_code, 0) - (fg_reserved_all - fg_reserved), 0),
		"produced": produced,
		"delivered": delivered,
		"pending_production": max(qty - produced, 0),
		"pending_delivery": max(qty - delivered, 0),
		"committed": _ds(committed),
		"mwos": [{"name": m.name, "date": _ds(m.date), "delivery_date": _ds(m.delivery_date), "work_order_no": m.work_order_no, "qty": flt(m.qty)} for m in mwos],
		"pwos": [{"name": p.name, "date": _ds(p.reference_date or getdate(p.creation))} for p in pwos if p.docstatus == 1],
		"draft_pwos": [p.name for p in pwos if p.docstatus == 0],
		"plans": [{"name": p.name, "status": p.production_status, "warehouse": p.warehouse, "synced": _ds(p.last_synced_on), "plan_qty": flt(p.finished_good_qty)} for p in plans],
		"production_plan_rows": plan_rows,
		"production_plans": plan_names,
		"work_orders": [
			{"name": w.name, "item": w.production_item, "qty": flt(w.qty), "share": round(f, 4), "produced": flt(w.produced_qty), "scrap": flt(w.process_loss_qty),
				"transferred": flt(w.material_transferred_for_manufacturing), "status": w.status, "bom": w.bom_no, "production_plan": w.production_plan,
				"planned_start": _ds(w.planned_start_date), "planned_end": _ds(w.planned_end_date), "actual_start": _ds(w.actual_start_date),
				"actual_end": _ds(w.actual_end_date), "expected": _ds(w.expected_delivery_date), "skip_transfer": bool(w.skip_transfer),
				"source_warehouse": w.source_warehouse, "wip_warehouse": w.wip_warehouse, "fg_warehouse": w.fg_warehouse,
				"multi_level": bool(w.use_multi_level_bom), "batches": ctx.batches.get(w.name, [])}
			for w, f in wo_links
		],
		"operations": operations,
		"operation_source": op_source,
		"workstations": sorted({o["workstation"] for o in operations if o.get("workstation")}),
		"op_names": sorted({o["operation"] for o in operations}),
		"quality": [{"name": q.name, "item_code": q.item_code, "level": q.inspection_level, "status": q.overall_status, "date": _ds(q.report_date), "draft": q.docstatus == 0} for q in qcs],
		"final_qc": final_ok,
		"delivery_notes": dn.notes.split(",") if dn else [],
		"last_delivery": _ds(dn.last_date) if dn else None,
		"material_source": material_source,
		"_lines": lines,
		"has_plan": bool(lines) or bool(plans),
		"wo_based": bool(wo_links) and not plans,
		"_wo_objs": wo_links,
	}


# --------------------------------------------------------------------------------------------
# priority + planning allocation
# --------------------------------------------------------------------------------------------


def _rank(rows, s):
	"""Planning priority: oldest order first (default) or earliest committed date first."""

	def key(r):
		base = (r["committed"] or "9999", r["order_date"] or "") if s["priority"] == "delivery_date" else (r["order_date"] or "", r["committed"] or "9999")
		return (*base, r["sales_order"], r["idx"])

	for pos, r in enumerate(sorted(rows, key=key), start=1):
		r["priority_rank"] = pos


def _allocate(rows, ctx, s, today):
	"""Share free stock, then open supply (Purchase / Subcontracting Orders), between order lines by priority.

	Protected first: real reservations (flowcon Stock Reservation + ERPNext Stock Reservation Entry,
	outstanding qty only), QC-accepted receipts, stock waiting for transfer and stock already sitting in
	WIP for a Work Order belong to their own order and are taken out of the free pool, so the same
	quantity is never counted twice. A supply document linked to an order line, its Production Plan or
	its Marketing WorkOrder serves that line first. Material Requests are never incoming stock."""
	ordered = sorted(rows, key=lambda r: r["priority_rank"])
	by_item = {}
	for r in ordered:
		for l in r["_lines"]:
			by_item.setdefault(l.item_code, []).append((r, l))

	for item, entries in by_item.items():
		physical = sum(b["qty"] for b in ctx.bins.get(item, []))
		projected = sum(b.get("projected", 0) for b in ctx.bins.get(item, []))
		reserved_real = sum(flt(c.reserved_qty) for c in ctx.claims.get(item, [])) + ctx.erp_reserved.get(item, 0)
		soft = sum(l.qc_accepted + l.transfer + l.get("in_wip", 0) for _, l in entries)
		free = max(physical - reserved_real - soft, 0)
		pool = {"physical": physical, "projected": projected, "reserved_real": reserved_real, "soft": soft, "free": free}

		for r, l in entries:
			l.pool = pool
			if l.need > 0 and free > 0:
				a = min(l.need, free)
				l.alloc_stock = a
				free -= a
		pool["free_left"] = free

		chunks = []
		for c in ctx.open_po.get(item, []):
			owners = set(ctx.po_owners.get((c.po, item), set()))
			flowcon_owner = next((cl.marketing_work_order for cl in ctx.claims.get(item, []) if cl.purchase_order == c.po), None) or ctx.po_owner.get(c.po)
			if flowcon_owner:
				owners.add(flowcon_owner)
			chunks.append(frappe._dict(po=c.po, doctype=c.doctype, left=c.pending, due=getdate(c.due) if c.due else None, supplier=c.supplier, po_date=c.po_date, owners=owners))
		chunks.sort(key=lambda c: (c.due or getdate("2999-12-31"), c.po))

		def take(l, chunk, owned):
			left = l.need - l.alloc_stock - sum(x["qty"] for x in l.incoming)
			if left <= 1e-9 or chunk.left <= 1e-9:
				return
			a = min(left, chunk.left)
			chunk.left -= a
			l.incoming.append({"po": chunk.po, "doctype": chunk.doctype, "qty": a, "due": _ds(chunk.due), "supplier": chunk.supplier, "po_date": _ds(chunk.po_date), "owned": owned})

		for chunk in chunks:
			if chunk.owners:
				for r, l in entries:
					if chunk.owners & l.owner_keys:
						take(l, chunk, True)
		for chunk in chunks:
			for r, l in entries:
				take(l, chunk, False)
		pool["incoming_total"] = sum(c.pending for c in ctx.open_po.get(item, []))
		pool["incoming_left"] = sum(c.left for c in chunks)

	for item, entries in by_item.items():
		taken = []
		for r, l in entries:
			l.earlier = [dict(t) for t in taken]
			if l.alloc_stock or l.incoming:
				taken.append({"so_item": r["id"], "sales_order": r["sales_order"], "customer": r["customer_name"], "order_date": r["order_date"], "committed": r["committed"], "rank": r["priority_rank"], "mwo": l.mwo, "stock": l.alloc_stock, "incoming": sum(x["qty"] for x in l.incoming)})

	for r in rows:
		r["materials"] = [_finish_line(r, l, ctx, s, today) for l in r["_lines"]]


def _finish_line(r, l, ctx, s, today):
	incoming_qty = sum(x["qty"] for x in l.incoming)
	uncovered = max(l.need - l.alloc_stock - incoming_qty, 0)
	usable = l.own + l.alloc_stock
	lead = ctx.item_lead.get(l.item_code)
	default_lead = {"Purchase": s["purchase_lead_days"], "Casting": s["casting_lead_days"], "Subcontract": s["subcontract_lead_days"], "Sub-assembly": s["mfg_days"]}[l.kind]
	lead_days = lead if lead is not None else default_lead
	lead_src = "item" if lead is not None else "default"

	dates, basis, confirmed, overdue = [], [], True, False
	if l.transfer > 0:
		dates.append(add_days(today, s["transfer_days"]))
		basis.append(f"{l.transfer:g} received — transfer/QC {s['transfer_days']}d")
		confirmed = False
	if l.alloc_stock > 0:
		dates.append(today)
		basis.append(f"{l.alloc_stock:g} from free stock (planning allocation)")
	for x in l.incoming:
		due = getdate(x["due"]) if x["due"] else None
		if due and due >= today:
			dates.append(due)
			basis.append(f"{x['qty']:g} on {x['po']} due {_fmt(due)}")
		else:
			overdue = True
			dates.append(add_days(today, s["overdue_po_buffer_days"]))
			basis.append(f"{x['qty']:g} on {x['po']} overdue (due {_fmt(due)}) — {s['overdue_po_buffer_days']}d buffer")
			confirmed = False
	requested = bool(l.purchase_requisition) or l.source_status in ("Requested", "Partially Ordered", "Ordered")
	mr = ctx.mr.get(l.item_code, [])
	if uncovered > 0:
		days = s["request_processing_days"] + lead_days
		dates.append(add_days(today, days))
		basis.append(f"{uncovered:g} not on any PO — {s['request_processing_days']}d processing + {lead_days}d {lead_src} lead time")
		confirmed = False

	short = max(l.required - usable, 0)
	ready_date = max(dates) if (dates and short > 0) else today

	took_stock = sum(e["stock"] for e in l.earlier)
	took_incoming = sum(e["incoming"] for e in l.earlier)
	if short <= 0:
		proc, reason, dept = "Ready", None, None
	elif uncovered > 0:
		proc = "Requested" if (requested or mr) else "Not requested"
		if took_stock > 0 and l.pool["physical"] > 0:
			reason, dept = "Stock allocated to earlier orders", "Planning"
		elif took_incoming > 0:
			reason, dept = "Incoming material allocated to earlier orders", "Purchase"
		elif requested or mr:
			reason, dept = "Purchase order not created", "Purchase"
		else:
			reason, dept = "Raw material shortage — not requested", "Planning"
	elif overdue:
		proc, reason, dept = "Overdue", "Delayed purchase order", "Purchase"
	elif l.incoming:
		proc, reason, dept = "Awaiting supplier", "Supplier lead time", "Purchase"
	elif l.transfer > 0:
		proc, reason, dept = "Transfer pending", "Material received but not yet usable", "Stores"
	else:
		proc, reason, dept = "From free stock", None, None

	receipts = []
	for po in {l.purchase_order} | {x["po"] for x in l.incoming}:
		if po:
			receipts += [dict(x, po=po) for x in ctx.receipts.get((po, l.item_code), [])]
	po_info = ctx.po_items.get((l.purchase_order, l.item_code)) if l.purchase_order else None
	own_others = [c for c in ctx.claims.get(l.item_code, []) if c.marketing_work_order != l.mwo and flt(c.reserved_qty) > 0]
	sre_others = [e for e in ctx.sre.by_item.get(l.item_code, []) if not (e.voucher_no in l.owner_keys or e.voucher_detail_no in l.owner_keys)]
	bins = ctx.bins.get(l.item_code, [])

	return {
		"source": l.source,
		"kind": l.kind,
		"item_code": l.item_code,
		"item_name": l.item_name,
		"uom": l.uom,
		"required": l.required,
		"plan_required": l.plan_required,
		"factor": l.factor,
		"actual_stock": l.pool["physical"],
		"projected": l.pool["projected"],
		"warehouses": [b for b in bins if b["qty"]],
		"reserved_own": l.reserved,
		"reserved_others": max(l.pool["reserved_real"] - l.reserved, 0),
		"reserved_others_list": [{"type": "flowcon Stock Reservation", "mwo": c.marketing_work_order, "reserved": flt(c.reserved_qty), "consumed": flt(c.consumed_qty), "required": flt(c.required_qty), "status": c.status, "reservation": c.name, "doctype": "Stock Reservation", "warehouse": c.warehouse} for c in own_others]
		+ [{"type": "Stock Reservation Entry", "voucher_type": e.voucher_type, "voucher_no": e.voucher_no, "reserved": flt(e.reserved_qty), "consumed": flt(e.consumed_qty) + flt(e.delivered_qty) + flt(e.transferred_qty), "required": flt(e.reserved_qty), "outstanding": flt(e.outstanding), "status": e.status, "reservation": e.name, "doctype": "Stock Reservation Entry", "warehouse": e.warehouse} for e in sre_others],
		"erp_reserved": ctx.erp_reserved.get(l.item_code, 0),
		"earlier_alloc": took_stock,
		"earlier_incoming": took_incoming,
		"earlier": l.earlier,
		"unallocated": l.pool["free"],
		"unallocated_left": l.pool["free_left"],
		"qc_accepted": l.qc_accepted,
		"consumed": l.consumed,
		"transferred": l.get("transferred", 0),
		"transfer": l.transfer,
		"alloc_stock": l.alloc_stock,
		"usable": usable,
		"covered": usable,
		"remaining": max(l.required - l.own, 0),
		"shortage": short,
		"incoming": l.incoming,
		"incoming_qty": incoming_qty,
		"uncovered": uncovered,
		"source_status": l.source_status,
		"proc_status": proc,
		"reason": reason,
		"dept": dept,
		"ready_date": str(ready_date),
		"ready_basis": "; ".join(basis) if short > 0 else "In hand",
		"confirmed": confirmed if short > 0 else True,
		"lead_days": lead_days,
		"lead_src": lead_src,
		"reservation": l.reservation,
		"reservation_status": l.reservation_status,
		"purchase_requisition": l.purchase_requisition,
		"requested": l.requested,
		"material_requests": mr,
		"purchase_order": l.purchase_order,
		"po_date": _ds(ctx.pos[l.purchase_order].transaction_date) if l.purchase_order else None,
		"po_due": _ds(po_info.schedule_date) if po_info else None,
		"ordered": po_info.qty if po_info else sum(x["qty"] for x in l.incoming),
		"received": po_info.received_qty if po_info else 0,
		"rejected": sum(x.get("rejected", 0) for x in receipts),
		"receipts": receipts,
		"subcontracting_order": l.subcontracting_order,
		"supplier": l.supplier,
		"remarks": l.remarks,
		"mwo": l.mwo,
	}


# --------------------------------------------------------------------------------------------
# indicators: manufacturing status, material, procurement, operations
# --------------------------------------------------------------------------------------------


def _summarise(row, ctx, s):
	mats = row["materials"]
	qty = row["qty"]
	row["total_lines"] = len(mats)
	row["ready_lines"] = sum(1 for m in mats if m["shortage"] <= 1e-9)
	row["readiness"] = round(sum((min(m["usable"] / m["required"], 1)) if m["required"] else 1 for m in mats) / len(mats) * 100) if mats else 0
	row["suppliers"] = sorted({x["supplier"] for m in mats for x in m["incoming"] if x.get("supplier")} | {m["supplier"] for m in mats if m.get("supplier")})

	# maximum buildable quantity now (own material + planning allocation of free stock)
	if not row["has_plan"]:
		row["makeable"] = None
	elif not mats:
		row["makeable"] = row["pending_production"]
	else:
		# flowcon / Work Order requirements cover the whole line (consumed qty counts as usable);
		# BOM-explosion requirements cover only the quantity still to be made
		from_bom = mats[0]["source"] == "bom"
		base_qty = row["pending_production"] if from_bom else qty
		caps = [math.floor((m["usable"] + 1e-9) / (m["required"] / base_qty)) for m in mats if m["required"] > 0 and base_qty]
		row["makeable"] = min([base_qty] + caps) - (0 if from_bom else row["produced"])
		row["makeable"] = max(min(row["makeable"], row["pending_production"]), 0)

	counts = {}
	for m in mats:
		if m["shortage"] > 0:
			counts[m["proc_status"]] = counts.get(m["proc_status"], 0) + 1
	row["proc_counts"] = counts
	if not row["has_plan"]:
		proc = "No material plan"
	elif not mats:
		proc = "No materials listed"
	elif not counts:
		proc = "No shortage"
	else:
		proc = next(lbl for key, lbl in (("Overdue", "Overdue procurement"), ("Not requested", "Not requested"), ("Requested", "Requested — no PO"), ("Awaiting supplier", "Awaiting supplier"), ("Transfer pending", "Transfer pending"), ("From free stock", "Covered by free stock")) if key in counts)
	row["procurement"] = proc

	if not row["has_plan"]:
		row["material_state"] = "No plan"
	elif row["ready_lines"] == row["total_lines"]:
		row["material_state"] = "Ready"
	elif any(m["uncovered"] > 0 for m in mats):
		row["material_state"] = "Short — not on order"
	else:
		row["material_state"] = "Short — incoming"

	# operation indicator — "started" only from recorded progress (completed qty, running / paused Job Cards)
	ops = row["operations"]
	started = any(o["completed_qty"] > 0 or o["status"] in ("Running", "Paused") or any(j["logs"] for j in o["job_cards"]) for o in ops)
	late = any(o["status"] == "Delayed" for o in ops)
	if not ops:
		op_status = "No operations"
	elif row["operation_source"] != "Work Order":
		op_status = "Planned (" + row["operation_source"] + ")"
	elif all(o["pending_qty"] <= 0 for o in ops):
		op_status = "Completed"
	elif any(o["status"] == "Running" for o in ops):
		op_status = "Running"
	elif any(o["status"] == "Paused" for o in ops):
		op_status = "Paused"
	elif started:
		op_status = "In progress (late)" if late else "In progress"
	else:
		op_status = "Not started (late)" if late else "Not started"
	row["operations_started"] = started
	row["operation_status"] = op_status

	# manufacturing status (one primary value; secondary blockers stay in the other indicators)
	wo_objs = row["_wo_objs"]
	produced, delivered = row["produced"], row["delivered"]
	covered_qty = max(row["planned_qty"], row["work_order_qty"], produced)
	if delivered >= qty and qty:
		status = "Delivered"
	elif any(w.status == "Stopped" for w, _ in wo_objs):
		status = "Stopped"
	elif row["so_status"] == "On Hold":
		status = "On Hold"
	elif produced >= qty and qty:
		status = "Partially Delivered" if delivered > 0 else "Ready for Dispatch"
	elif produced > 0 or any(w.status == "In Process" for w, _ in wo_objs) or started:
		status = "In Production"
	elif not row["bom"] and not row["plans"] and not row["is_purchase_item"]:
		status = "BOM Missing"
	elif not row["mwos"] and not row["production_plan_rows"] and not wo_objs:
		status = "Planning Pending"
	elif covered_qty + 1e-9 < qty and not row["plans"]:
		status = "Partially Planned"
	elif (row["production_plan_rows"] or row["mwos"]) and not wo_objs and not row["pwos"]:
		status = "Work Order Pending"
	elif not row["has_plan"]:
		status = "Planning Pending"
	elif row["material_state"] == "Ready":
		status = "Ready to Produce"
	elif "Not requested" in counts:
		has_mr = any(p["material_requests"] for p in row["production_plan_rows"])
		status = "Material Request Pending" if row["production_plan_rows"] and not has_mr else "Material Shortage"
	elif "Requested" in counts:
		status = "Purchase Pending"
	else:
		status = "Waiting for Materials"
	row["status"] = status

	# lifecycle chips
	if row["mwos"] or row["plans"]:
		stages = [
			{"key": "mwo", "label": "Marketing WO", "done": 1 if row["mwos"] else 0, "total": 1, "docs": [["Marketing WorkOrder", m["name"]] for m in row["mwos"]]},
			{"key": "pwo", "label": "Production WO", "done": 1 if row["pwos"] else 0, "total": 1, "docs": [["Production WorkOrder", p["name"]] for p in row["pwos"]] + [["Production WorkOrder", n] for n in row["draft_pwos"]]},
			{"key": "plan", "label": "Material plan", "done": 1 if row["plans"] else 0, "total": 1, "docs": [["Manufacturing Plan", p["name"]] for p in row["plans"]]},
		]
	else:
		stages = []
		if row["production_plan_rows"]:
			stages.append({"key": "pp", "label": "Production plan", "done": 1, "total": 1, "docs": [["Production Plan", p] for p in row["production_plans"]]})
		stages.append({"key": "wo", "label": "Work order", "done": 1 if wo_objs else 0, "total": 1, "docs": [["Work Order", w["name"]] for w in row["work_orders"]]})
	stages.append({"key": "material", "label": "Materials", "done": row["ready_lines"], "total": row["total_lines"], "docs": [["Work Order", w["name"]] for w in row["work_orders"]]})
	for op in ops:
		stages.append({"key": "op", "label": op["operation"], "done": op["completed_qty"], "total": op["planned_qty"], "docs": [["Job Card", j["name"]] for j in op["job_cards"]] or ([["Work Order", op["work_order"]]] if op["work_order"] else []), "op_row": op["row_id"], "planned": op["source"] != "Work Order"})
	if row["mwos"] or row["plans"]:
		stages.append({"key": "qc", "label": "Final QC", "done": min(row["final_qc"], qty), "total": qty, "docs": [["TS Quality Checking", q["name"]] for q in row["quality"] if q["level"] == "Final"]})
	stages.append({"key": "dispatch", "label": "Dispatch", "done": delivered, "total": qty, "docs": [["Delivery Note", n] for n in row["delivery_notes"]]})
	for st in stages:
		if st["total"]:
			st["pct"] = round(min(flt(st["done"]) / flt(st["total"]), 1) * 100)
		else:
			st["pct"] = 100 if (st["key"] == "material" and row["has_plan"]) else 0
		st["state"] = "done" if st["pct"] >= 100 else ("active" if st["pct"] > 0 else "waiting")
	row["stages"] = stages
	# overall progress shown on the page = average of the steps; production completion itself is
	# always the manufactured finished-goods quantity (produced / ordered), never this average
	row["progress"] = round(sum(st["pct"] for st in stages) / len(stages))
	row["production_pct"] = round(min(produced / qty, 1) * 100) if qty else 0
	current = next((st for st in stages if st["state"] != "done"), None)
	row["current_stage"] = current["label"] if current else "Done"


# --------------------------------------------------------------------------------------------
# production schedule (finite capacity) + delivery forecast
# --------------------------------------------------------------------------------------------


def _schedule(rows, ctx, s, today, cal):
	for row in rows:
		short = [m for m in row["materials"] if m["shortage"] > 0]
		row["material_ready"] = None if not row["has_plan"] else (max(getdate(m["ready_date"]) for m in short) if short else today)
		row["_driver"] = max(short, key=lambda m: m["ready_date"]) if short else None

	planner = cap.CapacityPlanner(cal.holidays if cal.has_list else set(), s["parallel_jobs"])
	ws_names = {o.get("workstation") for r in rows for o in r["operations"]} | {o.get("workstation") for ops in ctx.other_wo_ops.values() for o in ops}
	planner.load(ws_names)

	# 1) existing commitments outside the tracked order lines
	for wo_name, ops in ctx.other_wo_ops.items():
		w = ctx.other_wo.get(wo_name)
		earliest = max(today, getdate(w.planned_start_date)) if w and w.planned_start_date else today
		planner.schedule_operations([dict(o) for o in ops], earliest)

	# 2) tracked lines: already-running lines keep their place, then priority order
	queue = sorted(
		[r for r in rows if r["status"] not in ("Delivered", "Ready for Dispatch", "Partially Delivered")],
		key=lambda r: (0 if r["status"] == "In Production" else 1, r["priority_rank"]),
	)
	booked_wo = {}
	scheduled, pos = [], 0
	for row in queue:
		if row["material_ready"] is None:
			continue
		pos += 1
		row["queue_position"] = pos
		ops = [o for o in row["operations"] if o.get("remaining_mins", 0) > 0]
		basis = "workstations"
		if not row["operations"]:
			ops = cap.assumed_operation(row["pending_production"], row["qty"], s["mfg_days"])
			basis = "assumption"
		earliest = max(row["material_ready"], today)
		row["schedule_basis"] = basis
		row["workstations_used"] = sorted({o.get("workstation") or cap.NO_WORKSTATION for o in ops})
		row["slot_free"] = planner.first_free_day(row["workstations_used"], today)
		total_mins = sum(o["remaining_mins"] for o in ops)
		row["remaining_minutes"] = round(total_mins, 1)

		start = end = None
		wo_keys = {o["work_order"] for o in ops if o.get("work_order")}
		if wo_keys and wo_keys <= set(booked_wo):
			# consolidated Work Order already scheduled for another line — same dates, no second booking
			start = min(booked_wo[k][0] for k in wo_keys)
			end = max(booked_wo[k][1] for k in wo_keys)
		elif ops:
			make_now = row.get("makeable") or 0
			pending = row["pending_production"]
			if 0 < make_now < pending and row["material_ready"] > today and basis == "workstations":
				f = make_now / pending
				first = [dict(o, remaining_mins=o["remaining_mins"] * f) for o in ops]
				rest = [dict(o, remaining_mins=o["remaining_mins"] * (1 - f)) for o in ops]
				s1, e1 = planner.schedule_operations(first, today)
				s2, e2 = planner.schedule_operations(rest, max(row["material_ready"], e1 or today))
				start, end = s1 or s2, e2 or e1
				row["first_batch"] = {"qty": make_now, "start": _ds(s1), "end": _ds(e1)}
				ops = rest
			else:
				start, end = planner.schedule_operations(ops, earliest)
				row["first_batch"] = {"qty": pending, "start": _ds(start), "end": _ds(end)}
			for o in ops:
				for ro in row["operations"]:
					if ro.get("row_id") == o.get("row_id") and o.get("sched_end"):
						ro["expected_start"], ro["expected_end"] = o.get("sched_start"), o.get("sched_end")
			for k in wo_keys:
				booked_wo[k] = (start, end)
		if start is None:
			start = end = cal.next_working(earliest)
		row["prod_start"], row["prod_end"] = start, end
		row["capacity_bound"] = bool(start and getdate(start) > getdate(earliest))
		row["mfg_days_used"] = len([1 for i in range(date_diff(end, start) + 1) if cal.working(add_days(start, i))]) if start and end else None
		row["mfg_basis"] = basis
		mine = set(row["workstations_used"])
		row["ahead"] = [
			{"sales_order": o["sales_order"], "item_code": o["item_code"], "customer": o["customer_name"], "start": str(o["prod_start"]), "end": str(o["prod_end"]), "committed": o["committed"], "status": o["status"], "rank": o["priority_rank"], "workstations": sorted(mine & set(o["workstations_used"]))}
			for o in scheduled
			if mine & set(o["workstations_used"]) and o["prod_end"] >= getdate(earliest)
		]
		scheduled.append(row)
	ctx.planner = planner


def _deliver_after(cal, s, d, row):
	ops = " ".join(o["operation"].lower() for o in row["operations"])
	qc_days = 0 if any(k in ops for k in ("inspection", "quality", "qc", "testing")) else s["qc_days"]
	pack_days = 0 if "pack" in ops else s["packing_days"]
	qc = cal.add(d, qc_days)
	packed = cal.add(qc, pack_days)
	dispatch = cal.add(packed, s["dispatch_days"])
	customer = cal.add(dispatch, s["transport_days"]) if s["transport_days"] else dispatch
	return qc, packed, dispatch, customer, qc_days, pack_days


def _finalise(row, s, today, cal):
	committed = getdate(row["committed"]) if row["committed"] else None
	driver = row.pop("_driver", None)
	mr = row.get("material_ready")
	row["transport_known"] = bool(s["transport_days"])

	for k in ("qc_date", "packed_date", "dispatch_date", "expected_delivery", "partial", "variance", "confidence"):
		row.setdefault(k, None)
	if row["status"] == "Delivered":
		row.update(expected_delivery=row["last_delivery"], variance=date_diff(row["last_delivery"], committed) if row["last_delivery"] and committed else None, risk="Delivered", confidence="Actual")
	else:
		base = today if row["status"] in ("Ready for Dispatch", "Partially Delivered") else row.get("prod_end")
		if base:
			qc, packed, dispatch, customer, qc_days, pack_days = _deliver_after(cal, s, base, row)
			row.update(qc_date=str(qc), packed_date=str(packed), dispatch_date=str(dispatch), expected_delivery=str(customer))
			row["qc_in_routing"], row["packing_in_routing"] = qc_days == 0 and s["qc_days"] > 0, pack_days == 0 and s["packing_days"] > 0
			row["variance"] = date_diff(customer, committed) if committed else None
			est = [m for m in row["materials"] if m["shortage"] > 0 and not m["confirmed"]]
			level = 2 if not est else (1 if len(est) <= 3 else 0)
			if row.get("schedule_basis") == "assumption":
				level = min(level, 1)
			row["confidence"] = ("Low", "Medium", "High")[level]
			fb = row.get("first_batch")
			if fb and fb["qty"] < row["pending_production"] and fb.get("end"):
				pd = _deliver_after(cal, s, getdate(fb["end"]), row)[3]
				row["partial"] = {"qty": fb["qty"], "date": str(pd)}
		else:
			row.update(variance=None, confidence="None")

	row["material_ready"] = _ds(mr)
	row["prod_start"] = _ds(row.get("prod_start"))
	row["prod_end"] = _ds(row.get("prod_end"))
	row["slot_free"] = _ds(row.get("slot_free"))
	for k, v in (("ahead", []), ("queue_position", None), ("capacity_bound", False), ("first_batch", None), ("mfg_days_used", None), ("schedule_basis", None), ("workstations_used", []), ("remaining_minutes", 0)):
		row.setdefault(k, v)

	if row["status"] != "Delivered":
		v = row["variance"]
		if committed and committed < today:
			risk = "Overdue"
		elif row["expected_delivery"] is None:
			risk = "Forecast unavailable"
		elif v is None:
			risk = "No commitment date"
		elif v > 0:
			risk = "Expected delay"
		elif v >= -s["at_risk_days"]:
			risk = "At risk"
		elif v <= -14:
			risk = "Ahead of schedule"
		else:
			risk = "On track"
		row["risk"] = risk

	row["action"] = _action(row, driver, s)


def _action(row, driver, s):
	impact = ""
	if row.get("variance") is not None and row["status"] != "Delivered":
		v = row["variance"]
		impact = f"{v} day(s) late against the committed {_fmt(row['committed'])}" if v > 0 else f"{abs(v)} day(s) ahead of the committed {_fmt(row['committed'])}" if v < 0 else "on the committed date"
	partial = ""
	if row.get("partial"):
		partial = f" {row['partial']['qty']:g} can be made from material in hand and delivered about {_fmt(row['partial']['date'])}."
	base = {"impact": impact, "subject": None, "qty": None, "doc": None, "resolve": None, "next": None}
	st = row["status"]
	if st == "Delivered":
		return dict(base, bottleneck="None — delivered", dept="—", text=f"Delivered on {_fmt(row['last_delivery'])}.")
	if st == "Stopped":
		wo = next((w["name"] for w in row["work_orders"] if w["status"] == "Stopped"), None)
		return dict(base, bottleneck="Work Order stopped", next="Restart or close the Work Order", dept="Production", subject=row["item_code"], qty=row["pending_production"], doc=["Work Order", wo], text=f"{wo} is stopped. Restart it or close it to continue production.")
	if st == "On Hold":
		return dict(base, bottleneck="Sales Order on hold", next="Resume the Sales Order", dept="Sales", subject=row["item_code"], qty=row["qty"], doc=["Sales Order", row["sales_order"]], text=f"{row['sales_order']} is on hold. Production planning waits until it is resumed.")
	if st == "BOM Missing":
		return dict(base, bottleneck="Missing BOM", next="Create and submit a BOM", dept="Engineering", subject=row["item_code"], qty=row["qty"], doc=["Sales Order", row["sales_order"]], impact="Delivery date cannot be forecast",
			text=f"{row['item_code']} has no active default BOM, no BOM on the order line and no plan. Create and submit a BOM so material and operations can be planned.")
	if st in ("Planning Pending", "Partially Planned"):
		if row["mwos"]:
			return dict(base, bottleneck="Planning pending — no Manufacturing Plan", next="Sync the Manufacturing Plan", dept="Planning", subject=row["item_code"], qty=row["qty"], doc=["Marketing WorkOrder", row["mwos"][0]["name"]], impact="Delivery date cannot be forecast",
				text=f"{row['mwos'][0]['name']} has no Manufacturing Plan yet, so material needs are unknown. Open Production Planning and sync the plan for this work order.")
		if row["is_purchase_item"] and not row["bom"]:
			return dict(base, bottleneck="Bought-out item — supply from stock or purchase", next="Deliver from stock or raise MR / PO", dept="Purchase / Stores", subject=row["item_code"], qty=row["pending_delivery"], doc=["Sales Order", row["sales_order"]], impact="Delivery date cannot be forecast",
				text=f"{row['item_code']} has no BOM and is a purchase item. Deliver it from stock (FG stock {row['fg_stock']:g}) or raise a Material Request / Purchase Order.")
		short_qty = row["qty"] - max(row["planned_qty"], row["work_order_qty"], row["produced"])
		est = f" If released now, material would be ready about {_fmt(row['material_ready'])} and delivery about {_fmt(row['expected_delivery'])} — {impact} (estimate from the BOM)." if row.get("expected_delivery") else ""
		return dict(base, bottleneck="Planning pending" if st == "Planning Pending" else "Partially planned", next="Create a Production Plan / Work Order", dept="Production planning", subject=row["item_code"], qty=short_qty, doc=["Sales Order", row["sales_order"]],
			impact=impact or "Delivery date cannot be forecast",
			text=f"{short_qty:g} {row['uom']} of {row['item_code']} on {row['sales_order']} is not yet planned. Create a Production Plan or Work Order (or a Marketing WorkOrder) for it.{est}")
	if st in ("Ready for Dispatch", "Partially Delivered"):
		return dict(base, bottleneck="Finished goods awaiting dispatch", next="Inspect, pack and dispatch", dept="Quality / Dispatch", subject=row["item_code"], qty=row["pending_delivery"], doc=["Sales Order", row["sales_order"]], resolve=row["expected_delivery"],
			text=f"Production is complete; {row['pending_delivery']:g} {row['uom']} awaiting inspection, packing and dispatch. Expected delivery {_fmt(row['expected_delivery'])} — {impact}.")
	if st == "Work Order Pending":
		doc = ["Production Plan", row["production_plans"][0]] if row["production_plans"] else (["Marketing WorkOrder", row["mwos"][0]["name"]] if row["mwos"] else None)
		lead = f" Once released, material is ready {_fmt(row['material_ready'])} and delivery about {_fmt(row['expected_delivery'])} — {impact}." if row.get("expected_delivery") else ""
		return dict(base, bottleneck="Work Order not created", next="Release the Work Order", dept="Production planning", subject=row["item_code"], qty=row["pending_production"], doc=doc,
			text=f"The line is planned but no Work Order has been released yet.{lead}")
	delayed = [o for o in row["operations"] if o.get("status") == "Delayed"]
	if delayed:
		o = delayed[0]
		return dict(base, bottleneck="Operation delayed", next=f"Finish {o['operation']} on {o.get('workstation') or 'the workstation'}", dept="Production", subject=f"{o['operation']} @ {o.get('workstation') or '—'}", qty=o["pending_qty"], doc=["Work Order", o["work_order"]], resolve=o.get("expected_end") or row["prod_end"],
			text=f"{o['operation']} on {o['work_order']} was planned to finish {_fmt(o['planned_end'])} but {o['pending_qty']:g} are still pending. Expected now {_fmt(o.get('expected_end'))}; delivery {_fmt(row['expected_delivery'])} — {impact}.")
	if row.get("capacity_bound") and (not driver or getdate(row["prod_start"]) > getdate(driver["ready_date"])):
		ws = ", ".join(row["workstations_used"]) or "the shop"
		return dict(base, bottleneck="Previous manufacturing commitments", next="Wait for the workstation or change priority", dept="Production", subject=ws, qty=row["pending_production"], resolve=row["prod_start"],
			text=f"Material is ready by {_fmt(row['material_ready'])}, but {ws} is booked by {len(row['ahead'])} earlier order line(s) / Work Orders until {_fmt(row['prod_start'])}. Production completes {_fmt(row['prod_end'])}; expected delivery {_fmt(row['expected_delivery'])} — {impact}.")
	if driver:
		short = [m for m in row["materials"] if m["shortage"] > 0]
		same = [m for m in short if m["reason"] == driver["reason"]]
		po = driver["incoming"][-1]["po"] if driver["incoming"] else driver["purchase_order"]
		po_dt = driver["incoming"][-1]["doctype"] if driver["incoming"] else "Purchase Order"
		fallback = ["Manufacturing Plan", row["plans"][0]["name"]] if row["plans"] else (["Work Order", row["work_orders"][0]["name"]] if row["work_orders"] else (["Production Plan", row["production_plans"][0]] if row["production_plans"] else ["Sales Order", row["sales_order"]]))
		doc = [po_dt, po] if po else (["Purchase Requisition", driver["purchase_requisition"]] if driver["purchase_requisition"] else fallback)
		next_step = {
			"Delayed purchase order": f"Follow up with {driver['supplier'] or 'the supplier'} on {po}.",
			"Supplier lead time": f"Track {po} with the supplier; it is the last material to arrive.",
			"Purchase order not created": f"Convert {driver['purchase_requisition'] or 'the open Material Request'} into a Purchase Order.",
			"Material received but not yet usable": "Complete QC and transfer the received material to the planned warehouse.",
			"Stock allocated to earlier orders": "Free stock goes to earlier orders first — raise a Material Request, reserve stock, or change the priority rule.",
			"Incoming material allocated to earlier orders": "Open supply is covering earlier orders — order extra quantity or expedite.",
		}.get(driver["reason"], "Raise a Material Request / Purchase Requisition for the missing materials.")
		return dict(base, bottleneck=driver["reason"], next=next_step, dept=driver["dept"], subject=f"{driver['item_code']} ({driver['kind']})", qty=driver["shortage"], doc=doc, resolve=driver["ready_date"],
			text=f"{len(short)} of {row['total_lines']} material lines are short; {len(same)} for the same reason. Last to arrive: {driver['shortage']:g} {driver['uom'] or ''} {driver['item_code']} — {driver['ready_basis']}, ready about {_fmt(driver['ready_date'])}.{partial} Full quantity done {_fmt(row['prod_end'])}; expected delivery {_fmt(row['expected_delivery'])} — {impact}. Next: {next_step}")
	doc = ["Production WorkOrder", row["pwos"][0]["name"]] if row["pwos"] else (["Work Order", row["work_orders"][0]["name"]] if row["work_orders"] else None)
	return dict(base, bottleneck="Long manufacturing lead time", next="Run production as scheduled", dept="Production", subject=row["item_code"], qty=row["pending_production"], doc=doc, resolve=row["prod_end"],
		text=f"All materials are available. Production runs {_fmt(row['prod_start'])} – {_fmt(row['prod_end'])} ({row['mfg_days_used']} working days, {row.get('schedule_basis') or '—'} basis); expected delivery {_fmt(row['expected_delivery'])} — {impact}.")


# --------------------------------------------------------------------------------------------
# shop floor (real-time view) — see thirvu_manufacturing_report.services.shop_floor
# --------------------------------------------------------------------------------------------


@frappe.whitelist()
def get_shop_floor():
	from thirvu_manufacturing_report.services import shop_floor

	return shop_floor.get_shop_floor()


@frappe.whitelist()
def update_alert(alert_key, action, remarks=None):
	from thirvu_manufacturing_report.services import shop_floor

	return shop_floor.update_alert(alert_key, action, remarks)
