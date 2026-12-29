"""Creates one complete SAMPLE manufacturing flow on the site, for the Sales Order Manufacturing Tracker.

bench --site <site> execute thirvu_manufacturing_report.sample_flow.create_masters
bench --site <site> execute thirvu_manufacturing_report.sample_flow.create_transactions

Everything is named SAMPLE-... so it is easy to find and remove later.
"""

import frappe
from frappe.utils import add_days, add_to_date, get_datetime, getdate, nowdate

COMPANY = "FLOWCON ENGINEER INDIA PRIVATE LIMITED"
ABBR = "FEIPL"
STORES = f"Stores - {ABBR}"
WIP = f"Work In Progress - {ABBR}"
FG_WH = f"Finished Goods - {ABBR}"
HSN = "841311"
CUSTOMER = "SAMPLE Customer Pvt Ltd"
SUPPLIER = "SAMPLE Supplier Industries"

FINISHED = [
	("SAMPLE-FG-01", "Sample Centrifugal Pump 5HP", 45000),
	("SAMPLE-FG-02", "Sample Centrifugal Pump 10HP", 70000),
	("SAMPLE-FG-03", "Sample Monoblock Pump 2HP", 25000),
]
SUB_ASSEMBLY = ("SAMPLE-SA-01", "Sample Rotor Assembly", 3500)
# code, name, rate, purchase lead time (None = missing lead time on purpose)
RAW = [
	("SAMPLE-RM-01", "Sample Pump Casing", 2500, 15),
	("SAMPLE-RM-02", "Sample Impeller", 1200, 10),
	("SAMPLE-RM-03", "Sample Shaft", 800, 7),
	("SAMPLE-RM-04", "Sample Bearing", 150, 5),
	("SAMPLE-RM-05", "Sample Mechanical Seal", 600, 12),
	("SAMPLE-RM-06", "Sample Motor 5HP", 9000, 20),
	("SAMPLE-RM-07", "Sample Motor 10HP", 15000, 25),
	("SAMPLE-RM-08", "Sample Fastener Kit", 50, None),
]
WORKSTATIONS = [("SAMPLE Machining", 450), ("SAMPLE Assembly", 300), ("SAMPLE Testing", 350)]

# BOM: item -> (materials [(item, qty)], operations [(operation, minutes per unit, batch size)])
BOMS = {
	"SAMPLE-SA-01": ([("SAMPLE-RM-02", 1), ("SAMPLE-RM-03", 1), ("SAMPLE-RM-04", 2)], [("SAMPLE Machining", 30, 6)]),
	"SAMPLE-FG-01": ([("SAMPLE-SA-01", 1), ("SAMPLE-RM-01", 1), ("SAMPLE-RM-05", 1), ("SAMPLE-RM-06", 1), ("SAMPLE-RM-08", 1)],
		[("SAMPLE Machining", 45, 2), ("SAMPLE Assembly", 60, 2), ("SAMPLE Testing", 30, 2)]),
	"SAMPLE-FG-02": ([("SAMPLE-SA-01", 1), ("SAMPLE-RM-01", 1), ("SAMPLE-RM-05", 1), ("SAMPLE-RM-07", 1), ("SAMPLE-RM-08", 2)],
		[("SAMPLE Machining", 60, 2), ("SAMPLE Assembly", 90, 2), ("SAMPLE Testing", 45, 2)]),
	"SAMPLE-FG-03": ([("SAMPLE-RM-02", 1), ("SAMPLE-RM-03", 1), ("SAMPLE-RM-04", 2), ("SAMPLE-RM-06", 1), ("SAMPLE-RM-08", 1)],
		[("SAMPLE Assembly", 40, 2), ("SAMPLE Testing", 20, 2)]),
}


def _log(msg):
	print(msg)


def _item_group(name):
	if not frappe.db.exists("Item Group", name):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": name, "parent_item_group": "All Item Groups", "is_group": 0}).insert()
	return name


def _item(code, name, group, rate, purchase=True, sales=False, lead=None):
	if frappe.db.exists("Item", code):
		return
	doc = frappe.get_doc({
		"doctype": "Item",
		"item_code": code,
		"item_name": name,
		"item_group": group,
		"stock_uom": "Nos",
		"is_stock_item": 1,
		"include_item_in_manufacturing": 1,
		"is_purchase_item": 1 if purchase else 0,
		"is_sales_item": 1 if sales else 0,
		"valuation_rate": rate,
		"standard_rate": rate,
		"gst_hsn_code": HSN,
		"lead_time_days": lead or 0,
		"item_defaults": [{"company": COMPANY, "default_warehouse": STORES}],
	})
	doc.insert()
	if doc.name != code:
		frappe.throw(f"Item was renamed to {doc.name}")


def create_masters():
	frappe.flags.mute_messages = True
	fg_group = _item_group("SAMPLE Finished Goods")
	rm_group = _item_group("SAMPLE Raw Materials")

	for code, name, rate in FINISHED:
		_item(code, name, fg_group, rate, purchase=False, sales=True)
	_item(SUB_ASSEMBLY[0], SUB_ASSEMBLY[1], fg_group, SUB_ASSEMBLY[2], purchase=False)
	for code, name, rate, lead in RAW:
		_item(code, name, rm_group, rate, lead=lead)
	_log("items ok")

	for ws, rate in WORKSTATIONS:
		if not frappe.db.exists("Workstation", ws):
			frappe.get_doc({
				"doctype": "Workstation",
				"workstation_name": ws,
				"production_capacity": 1,
				"hour_rate_labour": rate,
				"working_hours": [{"start_time": "09:00:00", "end_time": "17:00:00"}],
			}).insert()
		if not frappe.db.exists("Operation", ws):
			frappe.get_doc({"doctype": "Operation", "name": ws, "__newname": ws, "workstation": ws, "create_job_card_based_on_batch_size": 1, "batch_size": 1}).insert(set_name=ws)
	_log("workstations + operations ok")

	if not frappe.db.exists("Customer", CUSTOMER):
		frappe.get_doc({"doctype": "Customer", "customer_name": CUSTOMER, "customer_type": "Company", "customer_group": "Commercial", "territory": "India", "gst_category": "Unregistered"}).insert()
	if not frappe.db.exists("Supplier", SUPPLIER):
		frappe.get_doc({"doctype": "Supplier", "supplier_name": SUPPLIER, "supplier_type": "Company", "supplier_group": "Local", "gst_category": "Unregistered"}).insert()
	_log("customer + supplier ok")

	for item in ["SAMPLE-SA-01", "SAMPLE-FG-01", "SAMPLE-FG-02", "SAMPLE-FG-03"]:
		if frappe.db.get_value("BOM", {"item": item, "docstatus": 1, "is_default": 1}):
			continue
		materials, operations = BOMS[item]
		bom = frappe.get_doc({
			"doctype": "BOM",
			"item": item,
			"company": COMPANY,
			"quantity": 1,
			"is_active": 1,
			"is_default": 1,
			"with_operations": 1,
			"rm_cost_as_per": "Valuation Rate",
			"items": [
				{"item_code": code, "qty": qty, "bom_no": frappe.db.get_value("BOM", {"item": code, "docstatus": 1, "is_default": 1}) if code == "SAMPLE-SA-01" else None, "source_warehouse": STORES}
				for code, qty in materials
			],
			"operations": [
				{"operation": op, "workstation": op, "time_in_mins": mins, "batch_size": batch, "sequence_id": idx}
				for idx, (op, mins, batch) in enumerate(operations, start=1)
			],
		})
		bom.insert()
		bom.submit()
		_log(f"BOM {bom.name} ok")
	frappe.db.commit()
	_log("MASTERS DONE")


def _bom(item):
	return frappe.db.get_value("BOM", {"item": item, "docstatus": 1, "is_default": 1})


def _days(n):
	return add_days(nowdate(), n)


def _submit(doc):
	doc.insert()
	doc.submit()
	return doc


def _stock_entry_from_wo(wo, purpose, qty, posting_date):
	from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

	skip = frappe.db.get_value("Work Order", wo, "skip_transfer")
	if purpose == "Material Transfer for Manufacture" and skip:
		_log(f"  {wo}: skip transfer to WIP (site default) — materials are consumed from Stores on Manufacture")
		return None

	se = frappe.get_doc(make_stock_entry(wo, purpose, qty))
	if purpose == "Material Transfer for Manufacture":
		se.to_warehouse = WIP
		for row in se.items:
			row.s_warehouse = row.s_warehouse or STORES
			row.t_warehouse = WIP
	elif purpose == "Manufacture" and not skip:
		se.from_warehouse = WIP
		for row in se.items:
			if not row.t_warehouse:
				row.s_warehouse = WIP
	_log(f"  {purpose} {wo} x{qty}: {len(se.items)} rows")
	se.set_posting_time = 1
	se.posting_date = posting_date
	se.posting_time = "10:00:00"
	return _submit(se)


def _slot(jc, start, minutes):
	"""Use the Job Card's own planned slot (capacity planning) so it never overlaps other cards."""
	if jc.get("scheduled_time_logs"):
		s = jc.scheduled_time_logs[0]
		return get_datetime(s.from_time), get_datetime(s.to_time), int(s.time_in_mins or minutes)
	return start, add_to_date(start, minutes=minutes), minutes


def _complete_job_card(name, start, minutes):
	jc = frappe.get_doc("Job Card", name)
	start, end, minutes = _slot(jc, start, minutes)
	jc.append("time_logs", {"from_time": start, "to_time": end, "time_in_mins": minutes, "completed_qty": jc.for_quantity})
	jc.save()
	jc.submit()
	return end


def _start_job_card(name, start, minutes):
	"""A job started on the floor but not finished: time logged, nothing completed yet."""
	jc = frappe.get_doc("Job Card", name)
	start, _, _ = _slot(jc, start, minutes)
	jc.append("time_logs", {"from_time": start, "to_time": add_to_date(start, minutes=minutes), "time_in_mins": minutes, "completed_qty": 0})
	jc.save()


def _job_cards(wo, operation):
	return frappe.get_all("Job Card", filters={"work_order": wo, "operation": operation, "docstatus": 0}, fields=["name", "for_quantity"], order_by="creation asc")


def _work_order(so, so_item, item, qty, fg_warehouse, start):
	wo = frappe.get_doc({
		"doctype": "Work Order",
		"company": COMPANY,
		"production_item": item,
		"bom_no": _bom(item),
		"qty": qty,
		"sales_order": so.name if so else None,
		"sales_order_item": so_item.name if so_item else None,
		"source_warehouse": STORES,
		"wip_warehouse": WIP,
		"fg_warehouse": fg_warehouse,
		"planned_start_date": get_datetime(f"{start} 09:00:00"),
		# the rotor sub-assembly has its own Work Order, so finished pumps consume the rotor itself
		"use_multi_level_bom": 0,
	})
	return _submit(wo)


def create_transactions():
	frappe.flags.mute_messages = True
	if frappe.db.exists("Sales Order", {"customer": CUSTOMER, "docstatus": ["<", 2]}):
		frappe.throw("A SAMPLE Sales Order already exists — not creating the flow twice.")

	# 1) opening stock for the fastener kit (it has no lead time and will not be on any PO)
	_submit(frappe.get_doc({
		"doctype": "Stock Entry", "stock_entry_type": "Material Receipt", "company": COMPANY,
		"set_posting_time": 1, "posting_date": _days(-15), "posting_time": "09:00:00",
		"items": [{"item_code": "SAMPLE-RM-08", "qty": 6, "t_warehouse": STORES, "basic_rate": 50, "uom": "Nos", "conversion_factor": 1}],
	}))
	_log("opening stock ok")

	# 2) Sales Order: three pumps, three delivery commitments
	so = frappe.get_doc({
		"doctype": "Sales Order", "company": COMPANY, "customer": CUSTOMER, "custom_order_for": "Pump",
		"transaction_date": _days(-6), "delivery_date": _days(31), "set_warehouse": FG_WH,
		"items": [
			{"item_code": "SAMPLE-FG-01", "qty": 4, "rate": 45000, "delivery_date": _days(31), "warehouse": FG_WH},
			{"item_code": "SAMPLE-FG-02", "qty": 2, "rate": 70000, "delivery_date": _days(46), "warehouse": FG_WH},
			{"item_code": "SAMPLE-FG-03", "qty": 5, "rate": 25000, "delivery_date": _days(18), "warehouse": FG_WH},
		],
	})
	_submit(so)
	lines = {row.item_code: row for row in so.items}
	_log(f"sales order {so.name} ok")

	# 3) Material Request for every raw material the order needs (multi-level BOM exploded)
	need = {}
	for row in so.items:
		for e in frappe.get_all("BOM Explosion Item", filters={"parent": _bom(row.item_code)}, fields=["item_code", "stock_qty"]):
			need[e.item_code] = need.get(e.item_code, 0) + e.stock_qty * row.qty
	mr = _submit(frappe.get_doc({
		"doctype": "Material Request", "material_request_type": "Purchase", "company": COMPANY,
		"transaction_date": _days(-6), "schedule_date": _days(10), "set_warehouse": STORES,
		"items": [{"item_code": k, "qty": v, "schedule_date": _days(10), "warehouse": STORES, "uom": "Nos", "conversion_factor": 1, "sales_order": so.name} for k, v in sorted(need.items())],
	}))
	_log(f"material request {mr.name} ok: {need}")

	# 4) Purchase Order from the Material Request — everything except the fastener kit
	from erpnext.stock.doctype.material_request.material_request import make_purchase_order

	po = frappe.get_doc(make_purchase_order(mr.name))
	po.supplier = SUPPLIER
	po.transaction_date = _days(-5)
	po.items = [row for row in po.items if row.item_code != "SAMPLE-RM-08"]
	due = {"SAMPLE-RM-02": -3, "SAMPLE-RM-03": -3, "SAMPLE-RM-04": -3, "SAMPLE-RM-01": 5, "SAMPLE-RM-06": 8, "SAMPLE-RM-05": -2, "SAMPLE-RM-07": 20}
	rates = {code: rate for code, _, rate, _ in RAW}
	for row in po.items:
		row.schedule_date = _days(due[row.item_code])
		row.rate = rates[row.item_code]
	po.schedule_date = min(row.schedule_date for row in po.items)
	_submit(po)
	_log(f"purchase order {po.name} ok")

	# 5) Purchase Receipt: impeller/shaft/bearing in full, casing and 5HP motor partly
	from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

	pr = frappe.get_doc(make_purchase_receipt(po.name))
	received = {"SAMPLE-RM-02": None, "SAMPLE-RM-03": None, "SAMPLE-RM-04": None, "SAMPLE-RM-01": 3, "SAMPLE-RM-06": 4}
	pr.items = [row for row in pr.items if row.item_code in received]
	for row in pr.items:
		if received[row.item_code] is not None:
			row.qty = received[row.item_code]
			row.received_qty = received[row.item_code]
	pr.set_warehouse = STORES
	pr.set_posting_time = 1
	pr.posting_date = _days(-2)
	pr.posting_time = "08:00:00"
	_submit(pr)
	_log(f"purchase receipt {pr.name} ok: " + ", ".join(f"{r.item_code}={r.qty}/{r.stock_qty}@{r.warehouse}" for r in pr.items))

	# 6) Rotor sub-assembly: Work Order -> transfer -> Machining job card -> manufacture 6 into Stores
	wo_sa = _work_order(None, None, "SAMPLE-SA-01", 6, STORES, _days(-2))
	_stock_entry_from_wo(wo_sa.name, "Material Transfer for Manufacture", 6, _days(-2))
	t = get_datetime(f"{_days(-2)} 09:00:00")
	for jc in _job_cards(wo_sa.name, "SAMPLE Machining"):
		t = _complete_job_card(jc.name, t, 30 * jc.for_quantity)
	_stock_entry_from_wo(wo_sa.name, "Manufacture", 6, _days(-1))
	_log(f"sub-assembly work order {wo_sa.name} completed")

	# 7) SAMPLE-FG-03 (5 pumps): material for 4 transferred, 4 assembled, 2 tested, 2 made, 2 delivered
	wo3 = _work_order(so, lines["SAMPLE-FG-03"], "SAMPLE-FG-03", 5, FG_WH, _days(-1))
	_stock_entry_from_wo(wo3.name, "Material Transfer for Manufacture", 4, _days(-1))
	t = get_datetime(f"{_days(-1)} 09:00:00")
	assembly = _job_cards(wo3.name, "SAMPLE Assembly")
	testing = _job_cards(wo3.name, "SAMPLE Testing")
	t = _complete_job_card(assembly[0].name, t, 40 * assembly[0].for_quantity)
	t = _complete_job_card(testing[0].name, add_to_date(t, minutes=10), 20 * testing[0].for_quantity)
	t = _complete_job_card(assembly[1].name, add_to_date(t, minutes=10), 40 * assembly[1].for_quantity)
	_start_job_card(testing[1].name, get_datetime(f"{_days(0)} 09:30:00"), 15)
	_stock_entry_from_wo(wo3.name, "Manufacture", 2, _days(0))
	_log(f"FG-03 work order {wo3.name}: 2 of 5 produced")

	# 8) SAMPLE-FG-01 (4 pumps): Work Order released, waiting for seal / motor / casing
	wo1 = _work_order(so, lines["SAMPLE-FG-01"], "SAMPLE-FG-01", 4, FG_WH, _days(3))
	_log(f"FG-01 work order {wo1.name} released (not started)")
	# SAMPLE-FG-02 is left without a Work Order: planning pending.

	frappe.db.commit()

	# 9) partial delivery of the 2 finished FG-03 pumps (kept separate: GST rules may block it)
	try:
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note

		dn = frappe.get_doc(make_delivery_note(so.name))
		dn.items = [row for row in dn.items if row.item_code == "SAMPLE-FG-03"]
		for row in dn.items:
			row.qty = 2
			row.warehouse = FG_WH
		dn.set_posting_time = 1
		dn.posting_date = _days(0)
		dn.posting_time = "16:00:00"
		_submit(dn)
		frappe.db.commit()
		_log(f"delivery note {dn.name}: 2 x FG-03 delivered")
	except Exception as e:
		frappe.db.rollback()
		_log(f"delivery note skipped: {e}")

	_log("TRANSACTIONS DONE: " + so.name)


def fix_fg01_work_order():
	"""Re-create the not-started FG-01 Work Order without exploding the rotor sub-assembly."""
	frappe.flags.mute_messages = True
	old = frappe.db.get_value("Work Order", {"production_item": "SAMPLE-FG-01", "docstatus": 1, "status": "Not Started"}, "name")
	if not old:
		frappe.throw("No not-started SAMPLE-FG-01 Work Order found")
	wo = frappe.get_doc("Work Order", old)
	so = frappe.get_doc("Sales Order", wo.sales_order)
	line = next(r for r in so.items if r.name == wo.sales_order_item)
	for jc in frappe.get_all("Job Card", filters={"work_order": old, "docstatus": 0}, pluck="name"):
		frappe.delete_doc("Job Card", jc)
	wo.reload()
	wo.cancel()
	new = _work_order(so, line, "SAMPLE-FG-01", 4, FG_WH, _days(3))
	frappe.db.commit()
	_log(f"cancelled {old}, created {new.name} (rotor consumed as sub-assembly)")


def return_wip_to_stores():
	"""The site's Work Orders skip the WIP transfer; move any SAMPLE material left in WIP back to Stores."""
	frappe.flags.mute_messages = True
	rows = frappe.get_all("Bin", filters={"item_code": ["like", "SAMPLE-%"], "warehouse": WIP, "actual_qty": [">", 0]}, fields=["item_code", "actual_qty"])
	if not rows:
		_log("nothing in WIP")
		return
	se = _submit(frappe.get_doc({
		"doctype": "Stock Entry", "stock_entry_type": "Material Transfer", "company": COMPANY, "custom_qc_required": 0,
		"remarks": "SAMPLE: return material from WIP to Stores (site Work Orders skip the WIP transfer)",
		"items": [{"item_code": r.item_code, "qty": r.actual_qty, "s_warehouse": WIP, "t_warehouse": STORES, "uom": "Nos", "conversion_factor": 1} for r in rows],
	}))
	frappe.db.commit()
	_log(f"{se.name}: moved back to Stores: " + ", ".join(f"{r.item_code} {r.actual_qty:g}" for r in rows))



# --------------------------------------------------------------------------------------------
# Flow on three real pumps (real BOMs, SAMPLE customer / supplier)
# --------------------------------------------------------------------------------------------

REAL_LINES = [
	# item, qty, rate, delivery in days, scenario
	("FWVODGF173D", 2, 150000, 12, "A"),
	("FHSMFIF367B", 1, 220000, 30, "B"),
	("FWHOFFF115", 1, 180000, 45, "C"),
]
REAL_OPERATIONS = [("SAMPLE Machining", 120), ("SAMPLE Assembly", 180), ("SAMPLE Testing", 60)]
PLACEHOLDER_RATE = 100


def _bom_with_operations(item):
	"""A copy of the item's default BOM with operations added, NOT made default (real Work Orders keep
	using the current BOM). Re-used if it already exists."""
	existing = frappe.db.get_value("BOM", {"item": item, "docstatus": 1, "with_operations": 1, "is_active": 1}, "name")
	if existing:
		return existing
	base = frappe.get_doc("BOM", _bom(item))
	bom = frappe.copy_doc(base)
	bom.is_default = 0
	bom.is_active = 1
	bom.with_operations = 1
	bom.operations = []
	for idx, (op, mins) in enumerate(REAL_OPERATIONS, start=1):
		bom.append("operations", {"operation": op, "workstation": op, "time_in_mins": mins, "batch_size": 1, "sequence_id": idx})
	bom.insert()
	bom.submit()
	return bom.name


def _real_work_order(so, line, item, qty, bom, start):
	wo = frappe.get_doc({
		"doctype": "Work Order", "company": COMPANY, "production_item": item, "bom_no": bom, "qty": qty,
		"sales_order": so.name, "sales_order_item": line.name, "source_warehouse": STORES,
		"wip_warehouse": WIP, "fg_warehouse": FG_WH, "use_multi_level_bom": 1,
		"planned_start_date": get_datetime(f"{start} 09:00:00"),
	})
	return _submit(wo)


def create_real_items_flow():
	frappe.flags.mute_messages = True
	if frappe.db.exists("Sales Order Item", {"item_code": "FWHOFFF115", "docstatus": 1, "parent": ["in", frappe.get_all("Sales Order", filters={"customer": CUSTOMER, "docstatus": 1}, pluck="name") or [""]]}):
		frappe.throw("The real-items SAMPLE flow already exists — not creating it twice.")

	# 1) BOM versions with operations (Machining -> Assembly -> Testing)
	boms = {item: _bom_with_operations(item) for item, *_ in REAL_LINES}
	_log(f"BOMs with operations: {boms}")

	# 2) Sales Order
	so = _submit(frappe.get_doc({
		"doctype": "Sales Order", "company": COMPANY, "customer": CUSTOMER, "custom_order_for": "Pump",
		"transaction_date": _days(-8), "delivery_date": _days(45), "set_warehouse": FG_WH,
		"items": [{"item_code": item, "qty": qty, "rate": rate, "delivery_date": _days(due), "warehouse": FG_WH} for item, qty, rate, due, _ in REAL_LINES],
	}))
	lines = {row.item_code: row for row in so.items}
	_log(f"sales order {so.name} ok")

	# 3) requirement per item and per scenario line (multi-level BOM exploded to raw materials)
	need = {}  # item -> {"A": qty, "B": qty, "C": qty}
	for item, qty, _, _, sc in REAL_LINES:
		for e in frappe.get_all("BOM Explosion Item", filters={"parent": boms[item]}, fields=["item_code", "stock_qty"]):
			need.setdefault(e.item_code, {}).setdefault(sc, 0)
			need[e.item_code][sc] += e.stock_qty * qty
	items = sorted(need)
	total = {k: sum(v.values()) for k, v in need.items()}

	# 4) Material Request for everything
	mr = _submit(frappe.get_doc({
		"doctype": "Material Request", "material_request_type": "Purchase", "company": COMPANY,
		"transaction_date": _days(-8), "schedule_date": _days(10), "set_warehouse": STORES,
		"items": [{"item_code": k, "qty": total[k], "schedule_date": _days(10), "warehouse": STORES, "sales_order": so.name} for k in items],
	}))
	_log(f"material request {mr.name}: {len(items)} items")

	# 5) decide what is received and when the rest is due
	only_c = [k for k in items if set(need[k]) == {"C"}]
	mr_only = set(only_c[-4:])  # stay on the Material Request: purchase order not created
	a_items = [k for k in items if "A" in need[k]]
	a_partial = set(a_items[:3])  # enough for 1 of the 2 FV 65 DG pumps
	b_only = [k for k in items if "B" in need[k] and "A" not in need[k]]
	b_overdue = set(b_only[::5])  # every 5th B-only part: PO overdue, not received
	c_ordered = [k for k in only_c if k not in mr_only]
	c_received = set(c_ordered[: len(c_ordered) * 3 // 10])

	plan = {}  # item -> (received qty, due day offset)
	for k in items:
		if k in mr_only:
			continue
		rec, due = 0.0, -4
		if "A" in need[k]:
			if k in a_partial:
				rec += need[k]["A"] / 2
				due = 10
			else:
				rec += need[k]["A"]
		if "B" in need[k]:
			if k in b_overdue:
				due = -2
			else:
				rec += need[k]["B"]
		if "C" in need[k]:
			if k in c_received or "A" in need[k] or "B" in need[k]:
				rec += need[k]["C"]
			else:
				due = 7 + (items.index(k) % 15)
		plan[k] = (rec, due)

	# 6) Purchase Order (everything except the Material-Request-only parts)
	from erpnext.stock.doctype.material_request.material_request import make_purchase_order

	po = frappe.get_doc(make_purchase_order(mr.name))
	po.supplier = SUPPLIER
	po.transaction_date = _days(-7)
	po.items = [row for row in po.items if row.item_code in plan]
	for row in po.items:
		row.schedule_date = _days(plan[row.item_code][1])
		row.rate = PLACEHOLDER_RATE
	po.schedule_date = min(row.schedule_date for row in po.items)
	_submit(po)
	_log(f"purchase order {po.name}: {len(po.items)} lines")

	# 7) Purchase Receipt for what has arrived
	from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

	pr = frappe.get_doc(make_purchase_receipt(po.name))
	keep = []
	for row in pr.items:
		qty = plan[row.item_code][0]
		if qty > 0:
			row.qty = qty
			row.received_qty = qty
			keep.append(row)
	pr.items = keep
	pr.set_warehouse = STORES
	pr.set_posting_time = 1
	pr.posting_date = _days(-3)
	pr.posting_time = "08:00:00"
	_submit(pr)
	_log(f"purchase receipt {pr.name}: {len(pr.items)} lines received")

	# 8) Work Orders + Job Cards
	t0 = get_datetime(f"{_days(-2)} 09:00:00")
	wo_a = _real_work_order(so, lines["FWVODGF173D"], "FWVODGF173D", 2, boms["FWVODGF173D"], _days(-2))
	for op, mins in REAL_OPERATIONS:  # first pump through every operation
		cards = _job_cards(wo_a.name, op)
		t0 = _complete_job_card(cards[0].name, t0, mins)
	_stock_entry_from_wo(wo_a.name, "Manufacture", 1, _days(0))
	_log(f"FWVODGF173D work order {wo_a.name}: 1 of 2 made")

	wo_b = _real_work_order(so, lines["FHSMFIF367B"], "FHSMFIF367B", 1, boms["FHSMFIF367B"], _days(-1))
	_complete_job_card(_job_cards(wo_b.name, "SAMPLE Machining")[0].name, get_datetime(f"{_days(-1)} 09:00:00"), 120)
	_start_job_card(_job_cards(wo_b.name, "SAMPLE Assembly")[0].name, get_datetime(f"{_days(0)} 09:00:00"), 60)
	_log(f"FHSMFIF367B work order {wo_b.name}: machining done, assembly started")

	wo_c = _real_work_order(so, lines["FWHOFFF115"], "FWHOFFF115", 1, boms["FWHOFFF115"], _days(5))
	_log(f"FWHOFFF115 work order {wo_c.name}: released")
	frappe.db.commit()

	# 9) deliver the finished FV 65 DG pump
	from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note

	dn = frappe.get_doc(make_delivery_note(so.name))
	dn.items = [row for row in dn.items if row.item_code == "FWVODGF173D"]
	for row in dn.items:
		row.qty = 1
		row.warehouse = FG_WH
	dn.set_posting_time = 1
	dn.posting_date = _days(0)
	dn.posting_time = "17:00:00"
	_submit(dn)
	frappe.db.commit()
	_log(f"delivery note {dn.name}: 1 x FWVODGF173D delivered")
	_log(f"DONE: {so.name} | MR {mr.name} | PO {po.name} | PR {pr.name} | WO {wo_a.name}, {wo_b.name}, {wo_c.name} | DN {dn.name}")


# --------------------------------------------------------------------------------------------
# Combined Production Plan across two Sales Orders (tests Production Plan Item Reference mapping)
# --------------------------------------------------------------------------------------------


def create_production_plan_sample():
	"""New SAMPLE Sales Order (SAMPLE-FG-02 × 1) + the existing SAMPLE-FG-02 × 2 line of FEI-26-04352,
	planned together in ONE combined Production Plan (combine items), with its sub-assembly and the
	consolidated Work Orders created by ERPNext's own Production Plan methods."""
	frappe.flags.mute_messages = True
	if frappe.db.exists("Production Plan Item", {"item_code": "SAMPLE-FG-02", "docstatus": 1}):
		frappe.throw("A submitted Production Plan for SAMPLE-FG-02 already exists.")
	old_so = frappe.db.get_value("Sales Order Item", {"item_code": "SAMPLE-FG-02", "docstatus": 1}, "parent")
	so = _submit(frappe.get_doc({
		"doctype": "Sales Order", "company": COMPANY, "customer": CUSTOMER, "custom_order_for": "Pump",
		"transaction_date": _days(-1), "delivery_date": _days(40), "set_warehouse": FG_WH,
		"items": [{"item_code": "SAMPLE-FG-02", "qty": 1, "rate": 70000, "delivery_date": _days(40), "warehouse": FG_WH}],
	}))
	_log(f"sales order {so.name} ok")

	pp = frappe.new_doc("Production Plan")
	pp.company = COMPANY
	pp.posting_date = _days(0)
	pp.get_items_from = "Sales Order"
	pp.combine_items = 1
	for name in (old_so, so.name):
		row = frappe.db.get_value("Sales Order", name, ["transaction_date", "customer", "grand_total"], as_dict=True)
		pp.append("sales_orders", {"sales_order": name, "sales_order_date": row.transaction_date, "customer": row.customer, "grand_total": row.grand_total})
	pp.get_items()
	pp.po_items = [r for r in pp.po_items if r.item_code == "SAMPLE-FG-02"]
	for r in pp.po_items:
		r.planned_start_date = get_datetime(f"{_days(2)} 09:00:00")
		r.warehouse = FG_WH
	pp.sub_assembly_warehouse = STORES
	pp.get_sub_assembly_items()
	for s in pp.sub_assembly_items:
		s.fg_warehouse = STORES
	pp.for_warehouse = STORES
	pp.insert()
	pp.submit()
	_log(f"production plan {pp.name}: items={[(r.item_code, r.planned_qty) for r in pp.po_items]} refs={[(r.sales_order, r.qty) for r in pp.get('prod_plan_references')]} subs={[(s.production_item, s.qty) for s in pp.sub_assembly_items]}")

	pp.reload()
	pp.make_work_order()
	wos = frappe.get_all("Work Order", filters={"production_plan": pp.name}, fields=["name", "production_item", "qty", "docstatus"])
	for w in wos:
		if w.docstatus == 0:
			doc = frappe.get_doc("Work Order", w.name)
			doc.use_multi_level_bom = 0
			doc.source_warehouse = STORES
			doc.wip_warehouse = WIP
			doc.save()
			doc.submit()
	frappe.db.commit()
	_log("work orders: " + ", ".join(f"{w.name} {w.production_item} x{w.qty:g}" for w in frappe.get_all("Work Order", filters={"production_plan": pp.name}, fields=["name", "production_item", "qty"])))
	_log(f"DONE: {so.name} + {old_so} -> {pp.name}")
