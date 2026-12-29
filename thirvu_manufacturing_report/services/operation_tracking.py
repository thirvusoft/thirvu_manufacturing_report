"""Dynamic manufacturing operations for an order line.

Source priority:
    1. Work Order exists  -> Work Order Operation rows (actual sequence, workstation, time, completed qty).
    2. Job Cards exist    -> linked to their operation ROW by Job Card.operation_id (not by name), so
                             repeated operation names in one Work Order stay separate.
    3. No Work Order yet  -> BOM Operation rows of the selected BOM (Routing rows are copied into the
                             BOM by ERPNext), shown as planned operations with no progress.

Recorded values (from documents) and calculated values are kept apart: every calculated field name
ends in "_calc" or is listed in CALCULATED.
"""

import frappe
from frappe.utils import flt, get_datetime, now_datetime

CALCULATED = ("remaining_mins", "processing_qty", "progress", "expected_end")


def _ds(d):
	return str(d) if d else None


def _per_batch_operations(operations):
	if not operations:
		return set()
	return set(frappe.get_all("Operation", filters={"name": ["in", list(operations)], "create_job_card_based_on_batch_size": 1}, pluck="name"))


def load_work_order_operations(work_orders):
	"""work_orders: {name: {qty, ...}} -> {work_order: [operation dict]}"""
	out = {}
	names = list(work_orders)
	if not names:
		return out

	ops = frappe.get_all(
		"Work Order Operation",
		filters={"parent": ["in", names], "parenttype": "Work Order"},
		fields=["name", "parent", "idx", "operation", "workstation", "workstation_type", "sequence_id", "status", "completed_qty",
			"process_loss_qty", "time_in_mins", "actual_operation_time", "planned_start_time", "planned_end_time",
			"actual_start_time", "actual_end_time", "batch_size"],
		order_by="parent, idx",
	)
	cards = frappe.get_all(
		"Job Card",
		filters={"work_order": ["in", names], "docstatus": ["<", 2]},
		fields=["name", "work_order", "operation", "operation_id", "workstation", "status", "docstatus", "is_paused", "is_corrective_job_card",
			"for_quantity", "total_completed_qty", "process_loss_qty", "batch_no", "expected_start_date", "expected_end_date",
			"actual_start_date", "actual_end_date", "total_time_in_mins"],
		order_by="creation asc",
	)
	logs = {}
	if cards:
		for tl in frappe.get_all(
			"Job Card Time Log",
			filters={"parent": ["in", [c.name for c in cards]], "parenttype": "Job Card"},
			fields=["parent", "from_time", "to_time", "time_in_mins", "completed_qty", "employee"],
			order_by="from_time asc",
		):
			logs.setdefault(tl.parent, []).append(tl)
	qi_pending = set()
	if cards:
		qi_pending = set(frappe.get_all("Quality Inspection", filters={"reference_type": "Job Card", "reference_name": ["in", [c.name for c in cards]], "docstatus": 0}, pluck="reference_name"))

	by_row, by_name = {}, {}
	for c in cards:
		if c.operation_id:
			by_row.setdefault(c.operation_id, []).append(c)
		else:
			by_name.setdefault((c.work_order, c.operation), []).append(c)

	now = now_datetime()
	for op in ops:
		wo = work_orders[op.parent]
		planned = flt(wo.get("qty"))
		done = flt(op.completed_qty)
		pending = max(planned - done, 0)
		jcs = by_row.get(op.name) or by_name.get((op.parent, op.operation), [])
		jc_out, employees, batches = [], set(), set()
		processing = 0.0
		for c in jcs:
			tl = logs.get(c.name, [])
			emps = sorted({t.employee for t in tl if t.employee})
			employees.update(emps)
			if c.batch_no:
				batches.add(c.batch_no)
			running = any(t.from_time and not t.to_time for t in tl)
			if c.docstatus == 0 and c.status == "Work In Progress" and not c.is_paused:
				processing += max(flt(c.for_quantity) - flt(c.total_completed_qty), 0)
			jc_out.append({
				"name": c.name, "status": "Paused" if c.is_paused else c.status, "draft": c.docstatus == 0,
				"corrective": bool(c.is_corrective_job_card), "for_qty": flt(c.for_quantity), "completed": flt(c.total_completed_qty),
				"loss": flt(c.process_loss_qty), "batch": c.batch_no, "employees": emps, "running": running,
				"expected_start": _ds(c.expected_start_date), "expected_end": _ds(c.expected_end_date),
				"actual_start": _ds(c.actual_start_date or (tl[0].from_time if tl else None)),
				"actual_end": _ds(c.actual_end_date), "mins": flt(c.total_time_in_mins),
				"logs": [{"from": _ds(t.from_time), "to": _ds(t.to_time), "mins": flt(t.time_in_mins), "qty": flt(t.completed_qty), "employee": t.employee} for t in tl],
				"qi_pending": c.name in qi_pending,
			})
		# Work Order Operation.time_in_mins is the total for the Work Order quantity (ERPNext
		# multiplies the per-unit / per-batch time by the qty when the WO is saved).
		remaining = flt(op.time_in_mins) * (pending / planned) if planned else 0
		status = op.status
		if any(j["status"] == "Paused" for j in jc_out) and status != "Completed":
			status = "Paused"
		elif any(j["running"] for j in jc_out):
			status = "Running"
		elif op.planned_end_time and get_datetime(op.planned_end_time) < now and pending > 0 and status != "Completed":
			status = "Delayed"
		out.setdefault(op.parent, []).append({
			"source": "Work Order", "work_order": op.parent, "row_id": op.name, "operation": op.operation,
			"sequence": op.sequence_id or op.idx, "has_sequence": bool(op.sequence_id), "workstation": op.workstation,
			"workstation_type": op.workstation_type, "status": status, "planned_qty": planned, "completed_qty": done,
			"pending_qty": pending, "processing_qty": processing, "output_qty": done, "scrap_qty": flt(op.process_loss_qty),
			"time_in_mins": flt(op.time_in_mins), "actual_mins": flt(op.actual_operation_time), "remaining_mins": round(remaining, 1),
			"planned_start": _ds(op.planned_start_time), "planned_end": _ds(op.planned_end_time),
			"actual_start": _ds(op.actual_start_time), "actual_end": _ds(op.actual_end_time),
			"progress": round(min(done / planned, 1) * 100) if planned else 0,
			"job_cards": jc_out, "employees": sorted(employees), "batches": sorted(batches),
			"qi_pending": any(j["qi_pending"] for j in jc_out),
		})
	_mark_parallel(out)
	return out


def planned_operations(boms_qty):
	"""Operations of BOMs with no Work Order yet. boms_qty: {bom: qty_to_make} -> {bom: [operation dict]}.
	Time follows ERPNext's Work Order rule (work_order.get_operation_time_per_unit):
	    fixed time        -> time_in_mins once
	    per batch          -> time_in_mins × qty / batch_size  (operation creates Job Cards per batch, or cost per BOM qty)
	    otherwise          -> time_in_mins / BOM qty × qty"""
	out = {}
	if not boms_qty:
		return out
	heads = {b.name: b for b in frappe.get_all("BOM", filters={"name": ["in", list(boms_qty)]}, fields=["name", "quantity", "routing", "with_operations"])}
	rows = frappe.get_all(
		"BOM Operation",
		filters={"parent": ["in", list(boms_qty)], "parenttype": "BOM"},
		fields=["parent", "idx", "operation", "workstation", "workstation_type", "time_in_mins", "fixed_time", "batch_size", "sequence_id", "set_cost_based_on_bom_qty"],
		order_by="parent, idx",
	)
	per_batch = _per_batch_operations({r.operation for r in rows})
	for r in rows:
		head = heads.get(r.parent)
		if not head or not head.with_operations:
			continue
		qty = flt(boms_qty[r.parent])
		if r.fixed_time:
			mins = flt(r.time_in_mins)
		elif (r.operation in per_batch or r.set_cost_based_on_bom_qty) and flt(r.batch_size):
			mins = flt(r.time_in_mins) * qty / flt(r.batch_size)
		else:
			mins = flt(r.time_in_mins) / (flt(head.quantity) or 1) * qty
		out.setdefault(r.parent, []).append({
			"source": "Routing" if head.routing else "BOM", "work_order": None, "row_id": f"{r.parent}#{r.idx}", "operation": r.operation,
			"sequence": r.sequence_id or r.idx, "has_sequence": bool(r.sequence_id), "workstation": r.workstation,
			"workstation_type": r.workstation_type, "status": "Planned", "planned_qty": qty, "completed_qty": 0,
			"pending_qty": qty, "processing_qty": 0, "output_qty": 0, "scrap_qty": 0, "time_in_mins": round(mins, 1),
			"actual_mins": 0, "remaining_mins": round(mins, 1), "planned_start": None, "planned_end": None,
			"actual_start": None, "actual_end": None, "progress": 0, "job_cards": [], "employees": [], "batches": [],
			"qi_pending": False,
		})
	_mark_parallel(out)
	return out


def _mark_parallel(by_parent):
	"""Operations sharing a Sequence ID can run at the same time (ERPNext only enforces order between
	different Sequence IDs). Without Sequence IDs every operation is treated as sequential — the
	conservative assumption."""
	for ops in by_parent.values():
		counts = {}
		for o in ops:
			if o["has_sequence"]:
				counts[o["sequence"]] = counts.get(o["sequence"], 0) + 1
		for o in ops:
			o["parallel"] = bool(o["has_sequence"] and counts.get(o["sequence"], 0) > 1)
