"""Links between a Sales Order Item and the standard ERPNext manufacturing documents.

All functions take bulk lists and run one query per document type (no queries inside loops).
Only submitted documents are used for quantities; cancelled documents are always excluded.

Production Plan links (ERPNext v16):
    Sales Order Item --sales_order_item--> Production Plan Item              (plan per order line)
    Sales Order Item --sales_order_item--> Production Plan Item Reference    (combined plans)
        Production Plan Item Reference.item_reference == Production Plan Item.sales_order_item
        of the combined row in the same plan (see production_plan.add_pp_ref / get_planned_qty_by_order_row)
    Production Plan Item --name--> Work Order.production_plan_item
    Production Plan Item --name--> Production Plan Sub Assembly Item.production_plan_item
    Production Plan --name--> Material Request Item.production_plan
"""

import frappe
from frappe.utils import flt, getdate

SRE_DONE = ("Delivered", "Cancelled", "Closed")
OPEN_SCO_EXCLUDED = ("Closed", "Completed", "Cancelled")


def _ds(d):
	return str(d) if d else None


# --------------------------------------------------------------------------------------------
# Production Plans
# --------------------------------------------------------------------------------------------


def load_production_plans(so_item_names):
	"""Returns frappe._dict(
		links={so_item: [{plan, plan_item, share_qty, factor}]},   factor = this line's share of the plan row
		plan_items={plan_item_name: row}, plans={plan: header}, subs={plan_item: [rows]},
		work_orders={plan_item: [wo]}, material_requests={plan: [rows]})"""
	out = frappe._dict(links={}, plan_items={}, plans={}, subs={}, work_orders={}, material_requests={})
	if not so_item_names:
		return out

	direct = frappe.db.sql(
		"""select ppi.name, ppi.parent, ppi.sales_order_item, ppi.planned_qty
		from `tabProduction Plan Item` ppi join `tabProduction Plan` pp on pp.name = ppi.parent
		where pp.docstatus = 1 and ppi.parenttype = 'Production Plan' and ppi.sales_order_item in %(s)s
			and ifnull(ppi.sales_order, '') != ''""",
		{"s": so_item_names},
		as_dict=True,
	)
	refs = frappe.db.sql(
		"""select r.parent, r.idx, r.item_reference, r.sales_order_item, r.qty
		from `tabProduction Plan Item Reference` r join `tabProduction Plan` pp on pp.name = r.parent
		where pp.docstatus = 1 and r.parent in (
			select distinct parent from `tabProduction Plan Item Reference` where sales_order_item in %(s)s)
		order by r.parent, r.idx""",
		{"s": so_item_names},
		as_dict=True,
	)

	# combined rows: Production Plan Item with no Sales Order whose sales_order_item is the reference key
	combined_rows = {}
	if refs:
		for ppi in frappe.db.sql(
			"""select name, parent, sales_order_item, planned_qty from `tabProduction Plan Item`
			where parenttype = 'Production Plan' and parent in %(p)s and ifnull(sales_order, '') = ''""",
			{"p": list({r.parent for r in refs})},
			as_dict=True,
		):
			combined_rows[(ppi.parent, ppi.sales_order_item)] = ppi

	# split each combined row over its references in order, exactly like
	# production_plan.allocate_reference_qty (qty above the references goes to the first reference)
	remaining = {k: flt(v.planned_qty) for k, v in combined_rows.items()}
	first_line = {}
	allocated = []
	for r in refs:
		key = (r.parent, r.item_reference)
		row = combined_rows.get(key)
		if not row:
			continue
		qty = min(flt(r.qty), max(remaining.get(key, 0), 0))
		remaining[key] = remaining.get(key, 0) - qty
		line = {"plan": r.parent, "plan_item": row.name, "so_item": r.sales_order_item, "share_qty": qty}
		allocated.append(line)
		first_line.setdefault(key, line)
	for key, line in first_line.items():
		line["share_qty"] += max(remaining.get(key, 0), 0)

	wanted = set(so_item_names)
	for line in allocated:
		if line["so_item"] in wanted:
			out.links.setdefault(line["so_item"], []).append(line)
	for d in direct:
		out.links.setdefault(d.sales_order_item, []).append({"plan": d.parent, "plan_item": d.name, "so_item": d.sales_order_item, "share_qty": flt(d.planned_qty)})

	plan_item_names = list({l["plan_item"] for ls in out.links.values() for l in ls})
	if not plan_item_names:
		return out

	for ppi in frappe.get_all(
		"Production Plan Item",
		filters={"name": ["in", plan_item_names]},
		fields=["name", "parent", "item_code", "bom_no", "planned_qty", "ordered_qty", "produced_qty", "pending_qty", "planned_start_date", "warehouse"],
	):
		out.plan_items[ppi.name] = ppi
	for ls in out.links.values():
		for l in ls:
			ppi = out.plan_items.get(l["plan_item"])
			l["factor"] = (l["share_qty"] / flt(ppi.planned_qty)) if ppi and flt(ppi.planned_qty) else 0

	plan_names = list({p.parent for p in out.plan_items.values()})
	for pp in frappe.get_all("Production Plan", filters={"name": ["in", plan_names]}, fields=["name", "status", "posting_date", "combine_items", "docstatus"]):
		out.plans[pp.name] = pp

	for sub in frappe.get_all(
		"Production Plan Sub Assembly Item",
		filters={"production_plan_item": ["in", plan_item_names], "parenttype": "Production Plan"},
		fields=["name", "parent", "production_plan_item", "production_item", "bom_no", "qty", "wo_produced_qty", "ordered_qty", "received_qty", "type_of_manufacturing", "supplier", "schedule_date", "bom_level"],
	):
		out.subs.setdefault(sub.production_plan_item, []).append(sub)

	sub_names = [s.name for ss in out.subs.values() for s in ss]
	for wo in frappe.get_all(
		"Work Order",
		filters={"docstatus": 1, "production_plan_item": ["in", plan_item_names]},
		fields=["name", "production_plan_item", "qty", "produced_qty", "status", "bom_no"],
	):
		out.work_orders.setdefault(wo.production_plan_item, []).append(wo)
	if sub_names:
		for wo in frappe.get_all(
			"Work Order",
			filters={"docstatus": 1, "production_plan_sub_assembly_item": ["in", sub_names]},
			fields=["name", "production_plan_sub_assembly_item", "production_item", "qty", "produced_qty", "status"],
		):
			out.work_orders.setdefault(("sub", wo.production_plan_sub_assembly_item), []).append(wo)

	for mr in frappe.db.sql(
		"""select distinct mri.parent as name, mri.production_plan, mr.status, mr.docstatus, mr.material_request_type
		from `tabMaterial Request Item` mri join `tabMaterial Request` mr on mr.name = mri.parent
		where mr.docstatus < 2 and mri.production_plan in %(p)s""",
		{"p": plan_names},
		as_dict=True,
	):
		out.material_requests.setdefault(mr.production_plan, []).append(mr)
	return out


def plan_rows_for_line(so_item, pp):
	"""Production plan details of one order line, with quantities split by the line's share."""
	rows = []
	for link in pp.links.get(so_item, []):
		ppi = pp.plan_items.get(link["plan_item"])
		if not ppi:
			continue
		f = link["factor"]
		header = pp.plans.get(ppi.parent) or frappe._dict()
		subs = []
		for s in pp.subs.get(ppi.name, []):
			wos = pp.work_orders.get(("sub", s.name), [])
			subs.append({
				"item_code": s.production_item, "bom": s.bom_no, "qty": flt(s.qty) * f, "type": s.type_of_manufacturing,
				"supplier": s.supplier, "schedule_date": _ds(s.schedule_date), "level": s.bom_level,
				"produced": flt(s.wo_produced_qty) * f, "received": flt(s.received_qty) * f,
				"work_orders": [{"name": w.name, "status": w.status} for w in wos],
			})
		rows.append({
			"plan": ppi.parent, "plan_item": ppi.name, "status": header.get("status"), "combined": bool(header.get("combine_items")) and f < 0.9999,
			"bom": ppi.bom_no, "planned": flt(ppi.planned_qty) * f, "wo_created": flt(ppi.ordered_qty) * f,
			"wo_pending": max(flt(ppi.planned_qty) - flt(ppi.ordered_qty), 0) * f, "produced": flt(ppi.produced_qty) * f,
			"planned_start": _ds(ppi.planned_start_date), "share": round(f, 4), "sub_assemblies": subs,
			"material_requests": [{"name": m.name, "status": m.status, "draft": m.docstatus == 0} for m in pp.material_requests.get(ppi.parent, [])],
			"work_orders": [w.name for w in pp.work_orders.get(ppi.name, [])],
		})
	return rows


# --------------------------------------------------------------------------------------------
# BOM selection priority
# --------------------------------------------------------------------------------------------


def default_boms(item_codes):
	if not item_codes:
		return {}
	return {
		b.item: b.name
		for b in frappe.get_all("BOM", filters={"item": ["in", list(item_codes)], "is_default": 1, "is_active": 1, "docstatus": 1}, fields=["item", "name"])
	}


def select_bom(work_orders, plan_rows, so_item_bom, flowcon_bom, default_bom):
	"""BOM priority: Work Order BOM(s) > Production Plan Item BOM > Sales Order Item BOM >
	Marketing WorkOrder BOM (flowcon) > the item's active default BOM. Returns (bom, source, all_boms)."""
	boms = []
	for w in work_orders:
		if w.get("bom_no") and w["bom_no"] not in [b["bom"] for b in boms]:
			boms.append({"bom": w["bom_no"], "source": "Work Order " + w["name"]})
	if boms:
		return boms[0]["bom"], "Work Order", boms
	for p in plan_rows:
		if p.get("bom"):
			return p["bom"], "Production Plan", [{"bom": p["bom"], "source": "Production Plan " + p["plan"]}]
	if so_item_bom:
		return so_item_bom, "Sales Order", [{"bom": so_item_bom, "source": "Sales Order Item"}]
	if flowcon_bom:
		return flowcon_bom, "Marketing WorkOrder", [{"bom": flowcon_bom, "source": "Marketing WorkOrder"}]
	if default_bom:
		return default_bom, "Item default", [{"bom": default_bom, "source": "Item default BOM"}]
	return None, None, []


def bom_requirements(boms_qty):
	"""Raw-material requirement from BOM Explosion Item (ERPNext's standard multi-level explosion).
	boms_qty: {bom: qty_to_make}. Returns {bom: [{item_code, item_name, stock_uom, qty}]}"""
	if not boms_qty:
		return {}
	bom_qty = {b.name: flt(b.quantity) or 1 for b in frappe.get_all("BOM", filters={"name": ["in", list(boms_qty)]}, fields=["name", "quantity"])}
	out = {}
	for e in frappe.get_all(
		"BOM Explosion Item",
		filters={"parent": ["in", list(boms_qty)], "parenttype": "BOM"},
		fields=["parent", "item_code", "item_name", "stock_uom", "stock_qty"],
		order_by="idx asc",
	):
		out.setdefault(e.parent, []).append({
			"item_code": e.item_code, "item_name": e.item_name, "stock_uom": e.stock_uom,
			"qty": flt(e.stock_qty) / bom_qty.get(e.parent, 1) * flt(boms_qty[e.parent]),
		})
	return out


# --------------------------------------------------------------------------------------------
# Stock Reservation Entries (standard)
# --------------------------------------------------------------------------------------------


def load_stock_reservations(item_codes):
	"""Active Stock Reservation Entries with the quantity still held.
	Outstanding = reserved − delivered − consumed − transferred (a transfer moves the stock out of the
	reserved warehouse, so it no longer sits there as reserved stock)."""
	out = frappe._dict(by_item={}, enabled=bool(frappe.db.get_single_value("Stock Settings", "enable_stock_reservation")))
	if not item_codes:
		return out
	for r in frappe.db.sql(
		"""select name, voucher_type, voucher_no, voucher_detail_no, item_code, warehouse, status,
			reserved_qty, delivered_qty, consumed_qty, transferred_qty,
			greatest(reserved_qty - ifnull(delivered_qty, 0) - ifnull(consumed_qty, 0) - ifnull(transferred_qty, 0), 0) as outstanding
		from `tabStock Reservation Entry`
		where docstatus = 1 and status not in %(done)s and item_code in %(items)s""",
		{"items": list(item_codes), "done": SRE_DONE},
		as_dict=True,
	):
		if flt(r.outstanding) > 0:
			out.by_item.setdefault(r.item_code, []).append(r)
	return out


def reserved_for(sre, item_code, voucher_type, voucher_nos=None, voucher_detail_nos=None):
	"""Outstanding reservation of an item for the given vouchers (or voucher rows)."""
	total = 0.0
	for r in sre.by_item.get(item_code, []):
		if r.voucher_type != voucher_type:
			continue
		if voucher_detail_nos is not None and r.voucher_detail_no not in voucher_detail_nos:
			continue
		if voucher_nos is not None and r.voucher_no not in voucher_nos:
			continue
		total += flt(r.outstanding)
	return total


# --------------------------------------------------------------------------------------------
# Batches, subcontracting supply, Purchase Invoices with Update Stock
# --------------------------------------------------------------------------------------------


def load_fg_batches(work_order_names):
	"""Finished-goods batches made by each Work Order (Manufacture Stock Entries, v16 bundles)."""
	out = {}
	if not work_order_names:
		return out
	rows = frappe.db.sql(
		"""select se.work_order, se.name as stock_entry, se.posting_date, sed.item_code, sed.transfer_qty,
			sed.batch_no, sed.serial_and_batch_bundle
		from `tabStock Entry Detail` sed join `tabStock Entry` se on se.name = sed.parent
		where se.docstatus = 1 and se.purpose = 'Manufacture' and se.work_order in %(w)s and sed.is_finished_item = 1""",
		{"w": list(work_order_names)},
		as_dict=True,
	)
	bundles = [r.serial_and_batch_bundle for r in rows if r.serial_and_batch_bundle]
	by_bundle = {}
	if bundles:
		for b in frappe.get_all("Serial and Batch Entry", filters={"parent": ["in", bundles]}, fields=["parent", "batch_no", "serial_no", "qty"]):
			by_bundle.setdefault(b.parent, []).append(b)
	for r in rows:
		entries = by_bundle.get(r.serial_and_batch_bundle) or ([frappe._dict(batch_no=r.batch_no, serial_no=None, qty=r.transfer_qty)] if r.batch_no else [])
		for b in entries:
			out.setdefault(r.work_order, []).append({"stock_entry": r.stock_entry, "date": _ds(r.posting_date), "batch": b.batch_no, "serial": b.serial_no, "qty": abs(flt(b.qty))})
		if not entries:
			out.setdefault(r.work_order, []).append({"stock_entry": r.stock_entry, "date": _ds(r.posting_date), "batch": None, "serial": None, "qty": flt(r.transfer_qty)})
	return out


def load_subcontracting_supply(item_codes):
	"""Open Subcontracting Order quantities (finished part to be received) — incoming supply."""
	out = {}
	if not item_codes or not frappe.db.table_exists("Subcontracting Order Item"):
		return out
	for r in frappe.db.sql(
		"""select sco.name as po, sco.supplier, sco.transaction_date as po_date, scoi.item_code,
			(scoi.qty - ifnull(scoi.received_qty, 0)) * ifnull(nullif(scoi.conversion_factor, 0), 1) as pending,
			scoi.schedule_date as due
		from `tabSubcontracting Order Item` scoi join `tabSubcontracting Order` sco on sco.name = scoi.parent
		where sco.docstatus = 1 and sco.status not in %(ex)s and scoi.item_code in %(items)s""",
		{"items": list(item_codes), "ex": OPEN_SCO_EXCLUDED},
		as_dict=True,
	):
		if flt(r.pending) > 1e-9:
			r.doctype = "Subcontracting Order"
			out.setdefault(r.item_code, []).append(r)
	return out


def load_invoice_receipts(po_names, item_codes):
	"""Receipts made through a Purchase Invoice with Update Stock, against the same Purchase Orders."""
	out = {}
	if not po_names or not item_codes:
		return out
	for r in frappe.db.sql(
		"""select pii.parent, pii.purchase_order, pii.item_code, pii.stock_qty, pi.posting_date
		from `tabPurchase Invoice Item` pii join `tabPurchase Invoice` pi on pi.name = pii.parent
		where pi.docstatus = 1 and pi.update_stock = 1 and pi.is_return = 0
			and pii.purchase_order in %(pos)s and pii.item_code in %(items)s""",
		{"pos": list(po_names), "items": list(item_codes)},
		as_dict=True,
	):
		out.setdefault((r.purchase_order, r.item_code), []).append({"name": r.parent, "doctype": "Purchase Invoice", "qty": flt(r.stock_qty), "date": _ds(r.posting_date)})
	return out
