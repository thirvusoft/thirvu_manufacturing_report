"""Shop-floor view: workstation activity, today's output and operator / shift-lead alerts.

Everything here is DERIVED FROM ERPNext RECORDS (Job Card time logs, Workstation status, Downtime
Entries, Work Orders, Quality Inspections). It is not machine telemetry: an open time log means
"an operator has logged work as started", not that a machine is physically running. No machine
data source is configured on this site; one can be added through a separate integration layer.

Targets use the routing's standard time (Work Order Operation minutes ÷ quantity) — the quantity
the workstation should complete in the elapsed working time at standard pace.
"""

import frappe
from frappe.utils import add_to_date, flt, get_datetime, getdate, now_datetime, time_diff_in_seconds

from thirvu_manufacturing_report.services.capacity_planning import DEFAULT_DAY_MINUTES, _clock_minutes

WS_STATUS_MAP = {"Problem": "Breakdown", "Maintenance": "Maintenance", "Setup": "Setup", "Off": "Offline"}
DOWNTIME_BREAKDOWN = ("Machine malfunction", "Machine Malfunction", "Breakdown")
SEVERITY_ORDER = {"High": 0, "Medium": 1, "Low": 2}


def _ds(d):
	return str(d) if d else None


def _current_shift(now):
	"""HRMS Shift Type whose window contains now (handles shifts crossing midnight)."""
	if not frappe.db.table_exists("Shift Type"):
		return None
	mins = now.hour * 60 + now.minute
	for s in frappe.get_all("Shift Type", fields=["name", "start_time", "end_time"]):
		a, b = _clock_minutes(s.start_time), _clock_minutes(s.end_time)
		if a is None or b is None:
			continue
		inside = a <= mins < b if a < b else (mins >= a or mins < b)
		if inside:
			start = now.replace(hour=int(a // 60), minute=int(a % 60), second=0, microsecond=0)
			if start > now:
				start = add_to_date(start, days=-1)
			length = (b - a) if a < b else (b + 1440 - a)
			return frappe._dict(name=s.name, start=start, minutes=length)
	return None


def get_shop_floor():
	frappe.has_permission("Job Card", "read", throw=True)
	now = now_datetime()
	today = getdate(now)
	day_start = get_datetime(f"{today} 00:00:00")
	shift = _current_shift(now)

	workstations = frappe.get_all("Workstation", fields=["name", "workstation_type", "plant_floor", "status", "production_capacity"], order_by="name")
	hours = {}
	for h in frappe.get_all("Workstation Working Hour", filters={"parenttype": "Workstation"}, fields=["parent", "start_time", "end_time", "enabled"]):
		if h.get("enabled") is not None and not h.enabled:
			continue
		hours.setdefault(h.parent, []).append((_clock_minutes(h.start_time), _clock_minutes(h.end_time)))

	cards = frappe.get_all(
		"Job Card",
		filters={"docstatus": 0, "status": ["not in", ["Completed", "Cancelled"]]},
		fields=["name", "work_order", "operation", "operation_id", "workstation", "status", "is_paused", "for_quantity", "total_completed_qty",
			"process_loss_qty", "production_item", "expected_start_date", "expected_end_date", "sequence_id", "time_required", "workstation_type"],
		order_by="expected_start_date asc",
	)
	logs_today = frappe.db.sql(
		"""select tl.parent, jc.workstation, jc.operation, jc.work_order, tl.from_time, tl.to_time, tl.time_in_mins,
			tl.completed_qty, tl.process_loss_qty, tl.employee
		from `tabJob Card Time Log` tl join `tabJob Card` jc on jc.name = tl.parent
		where jc.docstatus < 2 and (tl.to_time >= %(start)s or (tl.to_time is null and tl.from_time is not null))""",
		{"start": day_start},
		as_dict=True,
	)
	running = [l for l in logs_today if l.from_time and not l.to_time]
	wo_names = list({c.work_order for c in cards if c.work_order} | {l.work_order for l in logs_today if l.work_order})
	wos = {w.name: w for w in frappe.get_all("Work Order", filters={"name": ["in", wo_names or [""]]}, fields=["name", "sales_order", "production_item", "qty", "status", "expected_delivery_date"])}
	item_names = {}
	prod_items = {w.production_item for w in wos.values()} | {c.production_item for c in cards if c.production_item}
	if prod_items:
		item_names = {i.name: i.item_name for i in frappe.get_all("Item", filters={"name": ["in", list(prod_items)]}, fields=["name", "item_name"])}
	op_rows = {}
	if wo_names:
		for o in frappe.get_all("Work Order Operation", filters={"parent": ["in", wo_names], "parenttype": "Work Order"}, fields=["name", "parent", "operation", "time_in_mins"]):
			op_rows[o.name] = o
			op_rows.setdefault((o.parent, o.operation), o)
	employees = {}
	emp_ids = {l.employee for l in logs_today if l.employee}
	if emp_ids and frappe.db.table_exists("Employee"):
		employees = {e.name: e.employee_name for e in frappe.get_all("Employee", filters={"name": ["in", list(emp_ids)]}, fields=["name", "employee_name"])}
	downtimes = frappe.get_all(
		"Downtime Entry",
		filters={"docstatus": ["<", 2], "from_time": ["<=", now]},
		or_filters={"to_time": [">=", day_start]},
		fields=["name", "workstation", "from_time", "to_time", "stop_reason", "operator", "remarks"],
	) if frappe.db.table_exists("Downtime Entry") else []

	def per_unit(card_or_log):
		o = op_rows.get(card_or_log.get("operation_id")) or op_rows.get((card_or_log.get("work_order"), card_or_log.get("operation")))
		w = wos.get(card_or_log.get("work_order"))
		return flt(o.time_in_mins) / flt(w.qty) if o and w and flt(w.qty) else None

	out_ws = []
	for ws in workstations:
		machines = max(int(ws.production_capacity or 1), 1)
		w_cards = [c for c in cards if c.workstation == ws.name]
		w_logs = [l for l in logs_today if l.workstation == ws.name]
		w_running = [l for l in running if l.workstation == ws.name]
		w_down = [d for d in downtimes if d.workstation == ws.name and (not d.to_time or get_datetime(d.to_time) >= now)]
		# working window today: current shift, else the workstation's working hours, else 08:00–16:00 (assumed)
		if shift:
			win_start, win_minutes, window_src = shift.start, shift.minutes, "shift " + shift.name
		elif hours.get(ws.name):
			a = min(x[0] for x in hours[ws.name] if x[0] is not None)
			win_start = day_start.replace(hour=int(a // 60), minute=int(a % 60))
			win_minutes = sum((b - a2) if b > a2 else (b + 1440 - a2) for a2, b in hours[ws.name] if a2 is not None and b is not None)
			window_src = "workstation working hours"
		else:
			win_start, win_minutes, window_src = day_start.replace(hour=8), DEFAULT_DAY_MINUTES, "assumed 08:00–16:00"
		elapsed = max(min(time_diff_in_seconds(now, win_start) / 60, win_minutes), 0)

		good = sum(flt(l.completed_qty) for l in w_logs if l.to_time)
		loss = sum(flt(l.process_loss_qty) for l in w_logs if l.to_time)
		logged = sum(flt(l.time_in_mins) for l in w_logs if l.to_time) + sum(time_diff_in_seconds(now, l.from_time) / 60 for l in w_running)
		down_minutes = 0
		for d in [d for d in downtimes if d.workstation == ws.name]:
			a = max(get_datetime(d.from_time), day_start)
			b = min(get_datetime(d.to_time) if d.to_time else now, now)
			down_minutes += max(time_diff_in_seconds(b, a) / 60, 0)

		current = w_running[0] if w_running else None
		current_card = next((c for c in w_cards if current and c.name == current.parent), None)
		if not current_card:
			current_card = next((c for c in w_cards if c.status == "Work In Progress" or c.is_paused or c.status == "On Hold"), None)
		active_card = current_card
		rate_src = current_card or (w_cards[0] if w_cards else None)
		pu = per_unit(rate_src) if rate_src else None
		target = round(elapsed * machines / pu, 1) if pu else None

		if ws.status in WS_STATUS_MAP and ws.status != "Production":
			activity = WS_STATUS_MAP[ws.status]
		elif w_down:
			activity = "Breakdown" if any((d.stop_reason or "") in DOWNTIME_BREAKDOWN for d in w_down) else "Maintenance"
		elif w_running:
			activity = "Running"
		elif any(c.is_paused or c.status == "On Hold" for c in w_cards):
			activity = "Paused"
		elif w_cards:
			activity = "Idle"
		else:
			activity = "Idle" if logged else "Unknown"

		wo = wos.get(current.work_order) if current else None
		a_wo = wos.get(active_card.work_order) if active_card else None
		last_logs = sorted([l for l in w_logs if l.employee], key=lambda l: str(l.to_time or l.from_time))
		operator = (employees.get(current.employee) or current.employee) if current and current.employee else (employees.get(last_logs[-1].employee) if last_logs else None)
		note = ""
		if w_down:
			note = (w_down[0].stop_reason or "Downtime") + " — " + (w_down[0].remarks or "")[:60]
		elif ws.status in WS_STATUS_MAP and ws.status != "Production":
			note = f"Workstation status: {ws.status}"
		elif active_card and (active_card.is_paused or active_card.status == "On Hold"):
			note = "Job paused"
		elif not current and active_card:
			note = "Job in progress — no running time log"

		def q_row(c):
			w = wos.get(c.work_order)
			mins = flt(c.time_required) or ((per_unit(c) or 0) * max(flt(c.for_quantity) - flt(c.total_completed_qty), 0))
			return {"job_card": c.name, "operation": c.operation, "work_order": c.work_order, "status": "Paused" if c.is_paused else c.status,
				"qty": flt(c.for_quantity) - flt(c.total_completed_qty), "for_qty": flt(c.for_quantity), "done": flt(c.total_completed_qty),
				"sales_order": w.sales_order if w else None, "item": c.production_item, "item_name": item_names.get(c.production_item),
				"expected_start": _ds(c.expected_start_date), "expected_end": _ds(c.expected_end_date), "hours": round(mins / 60, 2) if mins else None}

		out_ws.append({
			"name": ws.name, "type": ws.workstation_type, "line": ws.plant_floor, "erp_status": ws.status, "machines": machines,
			"activity": activity, "activity_source": "ERPNext activity (Job Card time logs / workstation status / downtime)",
			"current": {
				"job_card": current.parent, "operation": current.operation, "work_order": current.work_order,
				"sales_order": wo.sales_order if wo else None, "item": wo.production_item if wo else None,
				"operator": employees.get(current.employee) or current.employee, "since": _ds(current.from_time),
				"running_minutes": round(time_diff_in_seconds(now, current.from_time) / 60),
			} if current else None,
			"active": {
				**q_row(active_card),
				"job_card": active_card.name, "operation": active_card.operation, "work_order": active_card.work_order,
				"sales_order": a_wo.sales_order if a_wo else None, "item": active_card.production_item,
				"item_name": item_names.get(active_card.production_item), "posted": flt(active_card.total_completed_qty),
				"for_qty": flt(active_card.for_quantity), "status": "Paused" if active_card.is_paused else active_card.status,
			} if active_card else None,
			"operator": operator, "note": note, "last_update": _ds(now),
			"rate_per_min": round(good / logged, 2) if logged > 0 else None,
			"std_rate_per_min": round(1 / pu, 2) if pu else None,
			"window": window_src, "elapsed_minutes": round(elapsed), "target_qty": target, "good_qty": good, "loss_qty": loss,
			"pending_target": max((target or 0) - good, 0) if target is not None else None,
			"achievement": round(good / target * 100) if target else None,
			"output_per_hour": round(good / (logged / 60), 2) if logged > 0 else 0,
			"utilisation": round(min(logged / (elapsed * machines), 1) * 100) if elapsed > 0 else 0,
			"logged_minutes": round(logged), "downtime_minutes": round(down_minutes),
			"downtime": [{"name": d.name, "reason": d.stop_reason, "from": _ds(d.from_time), "to": _ds(d.to_time)} for d in w_down],
			"queue": [q_row(c) for c in w_cards if not (active_card and c.name == active_card.name)],
		})

	alerts = _alerts(now, today, cards, running, wos, op_rows, out_ws, downtimes)
	totals = {
		"running": sum(1 for w in out_ws if w["activity"] == "Running"),
		"idle": sum(1 for w in out_ws if w["activity"] == "Idle"),
		"down": sum(1 for w in out_ws if w["activity"] in ("Breakdown", "Maintenance", "Offline")),
		"good_qty": sum(w["good_qty"] for w in out_ws),
		"loss_qty": sum(w["loss_qty"] for w in out_ws),
		"open_alerts": sum(1 for a in alerts if a["status"] != "Resolved"),
	}
	return {
		"now": _ds(now), "shift": {"name": shift.name, "start": _ds(shift.start), "minutes": shift.minutes} if shift else None,
		"workstations": out_ws, "alerts": alerts, "totals": totals,
		"telemetry": False, "telemetry_note": "No machine-monitoring source is connected. Activity is derived from ERPNext records.",
	}


def _alerts(now, today, cards, running, wos, op_rows, out_ws, downtimes):
	alerts = []

	def add(key, typ, severity, title, workstation=None, ref=None, operation=None, operator=None, work_order=None, when=None):
		alerts.append({"key": key, "type": typ, "severity": severity, "title": title, "workstation": workstation,
			"reference_doctype": ref[0] if ref else None, "reference_name": ref[1] if ref else None,
			"operation": operation, "operator": operator, "work_order": work_order, "when": _ds(when or now)})

	for c in cards:
		if c.is_paused or c.status == "On Hold":
			add(f"paused:{c.name}", "Job Card paused", "Medium", f"{c.operation} paused on {c.name}", c.workstation, ("Job Card", c.name), c.operation, work_order=c.work_order)
		elif c.status == "Open" and c.expected_start_date and now <= get_datetime(c.expected_start_date) <= add_to_date(now, hours=2):
			add(f"upcoming:{c.name}", "Upcoming operation", "Low", f"{c.operation} due to start {_ds(c.expected_start_date)[11:16]}", c.workstation, ("Job Card", c.name), c.operation, work_order=c.work_order, when=c.expected_start_date)

	open_wos = frappe.get_all("Work Order", filters={"docstatus": 1, "status": ["in", ["Not Started", "In Process"]]}, fields=["name", "qty", "expected_delivery_date", "planned_start_date", "sales_order", "source_warehouse", "status"])
	if open_wos:
		names = [w.name for w in open_wos]
		for o in frappe.get_all("Work Order Operation", filters={"parent": ["in", names], "parenttype": "Work Order", "planned_end_time": ["<", now]}, fields=["name", "parent", "operation", "workstation", "completed_qty", "planned_end_time"]):
			w = next(x for x in open_wos if x.name == o.parent)
			if flt(o.completed_qty) < flt(w.qty):
				add(f"opdelay:{o.name}", "Operation delayed", "High", f"{o.operation} on {o.parent} planned to finish {_ds(o.planned_end_time)[:16]}", o.workstation, ("Work Order", o.parent), o.operation, work_order=o.parent, when=o.planned_end_time)
		for w in open_wos:
			if w.expected_delivery_date and getdate(w.expected_delivery_date) < today:
				add(f"wooverdue:{w.name}", "Work Order overdue", "High", f"{w.name} expected {_ds(w.expected_delivery_date)} is overdue", ref=("Work Order", w.name), work_order=w.name)
		soon = [w for w in open_wos if w.status == "Not Started" and w.planned_start_date and get_datetime(w.planned_start_date) <= add_to_date(now, days=2)]
		if soon:
			items = frappe.get_all("Work Order Item", filters={"parent": ["in", [w.name for w in soon]], "parenttype": "Work Order"}, fields=["parent", "item_code", "source_warehouse", "required_qty", "transferred_qty", "consumed_qty"])
			stock = {}
			if items:
				for b in frappe.get_all("Bin", filters={"item_code": ["in", list({i.item_code for i in items})]}, fields=["item_code", "warehouse", "actual_qty"]):
					stock[(b.item_code, b.warehouse)] = flt(b.actual_qty)
			for w in soon:
				short = [i.item_code for i in items if i.parent == w.name and stock.get((i.item_code, i.source_warehouse or w.source_warehouse), 0) < flt(i.required_qty) - max(flt(i.transferred_qty), flt(i.consumed_qty)) - 1e-9]
				if short:
					add(f"material:{w.name}", "Material unavailable", "High", f"{w.name} starts {_ds(w.planned_start_date)[:16]} — {len(short)} material(s) not in stock ({', '.join(short[:3])}{'…' if len(short) > 3 else ''})", ref=("Work Order", w.name), work_order=w.name)

	for ws in out_ws:
		if ws["activity"] == "Breakdown":
			ref = ("Downtime Entry", ws["downtime"][0]["name"]) if ws["downtime"] else ("Workstation", ws["name"])
			add(f"breakdown:{ws['name']}:{ref[1]}", "Machine breakdown reported", "High", f"{ws['name']} reported down", ws["name"], ref)
		elif ws["activity"] == "Maintenance":
			add(f"maint:{ws['name']}:{today}", "Workstation under maintenance", "Medium", f"{ws['name']} is under maintenance", ws["name"], ("Workstation", ws["name"]))
		if ws["target_qty"] and ws["elapsed_minutes"] >= 60 and ws["achievement"] is not None and ws["achievement"] < 70:
			add(f"target:{ws['name']}:{today}", "Production below target", "Medium", f"{ws['name']}: {ws['good_qty']:g} done vs {ws['target_qty']:g} target ({ws['achievement']}%)", ws["name"], ("Workstation", ws["name"]))
		active = [l for l in running if l.workstation == ws["name"]]
		if len(active) > ws["machines"]:
			add(f"conflict:{ws['name']}:{today}", "Workstation scheduling conflict", "Medium", f"{len(active)} Job Cards running on {ws['name']} (capacity {ws['machines']})", ws["name"], ("Workstation", ws["name"]))

	if cards:
		for q in frappe.get_all("Quality Inspection", filters={"docstatus": 0, "reference_type": "Job Card", "reference_name": ["in", [c.name for c in cards]]}, fields=["name", "reference_name", "item_code", "creation"]):
			c = next((x for x in cards if x.name == q.reference_name), None)
			add(f"qi:{q.name}", "Quality inspection pending", "Medium", f"Inspection {q.name} pending for {q.item_code}", c.workstation if c else None, ("Quality Inspection", q.name), c.operation if c else None, work_order=c.work_order if c else None, when=q.creation)

	keys = [a["key"] for a in alerts]
	acks = {}
	if keys:
		for a in frappe.get_all("Manufacturing Alert", filters={"alert_key": ["in", keys]}, fields=["alert_key", "status", "acknowledged_by", "acknowledged_on", "resolved_by", "resolved_on", "remarks"]):
			acks[a.alert_key] = a
	for a in alerts:
		ack = acks.get(a["key"])
		a.update(status=ack.status if ack else "Open", acknowledged_by=ack.acknowledged_by if ack else None, acknowledged_on=_ds(ack.acknowledged_on) if ack else None,
			resolved_by=ack.resolved_by if ack else None, resolved_on=_ds(ack.resolved_on) if ack else None, remarks=ack.remarks if ack else None)
	alerts.sort(key=lambda a: (a["status"] == "Resolved", SEVERITY_ORDER.get(a["severity"], 3), a["when"] or ""))
	return alerts


def update_alert(alert_key, action, remarks=None):
	"""Acknowledge / resolve / reopen an alert. The alert's details are re-derived on the server."""
	frappe.has_permission("Manufacturing Alert", "write", throw=True)
	if action not in ("acknowledge", "resolve", "reopen"):
		frappe.throw(frappe._("Unknown action"))
	current = next((a for a in get_shop_floor()["alerts"] if a["key"] == alert_key), None)
	name = frappe.db.get_value("Manufacturing Alert", {"alert_key": alert_key})
	if not current and not name:
		frappe.throw(frappe._("This alert no longer exists. Refresh the shop-floor view."))
	doc = frappe.get_doc("Manufacturing Alert", name) if name else frappe.new_doc("Manufacturing Alert")
	if current:
		doc.update({"alert_key": alert_key, "alert_type": current["type"], "severity": current["severity"], "title": current["title"][:140],
			"workstation": current["workstation"], "reference_doctype": current["reference_doctype"], "reference_name": current["reference_name"]})
	now = now_datetime()
	if action == "acknowledge":
		doc.status, doc.acknowledged_by, doc.acknowledged_on = "Acknowledged", frappe.session.user, now
	elif action == "resolve":
		doc.status, doc.resolved_by, doc.resolved_on = "Resolved", frappe.session.user, now
		if not doc.acknowledged_by:
			doc.acknowledged_by, doc.acknowledged_on = frappe.session.user, now
	else:
		doc.status = "Open"
		doc.resolved_by = doc.resolved_on = None
	if remarks:
		doc.remarks = remarks
	doc.save()
	return {"key": alert_key, "status": doc.status, "acknowledged_by": doc.acknowledged_by, "acknowledged_on": _ds(doc.acknowledged_on), "resolved_by": doc.resolved_by, "resolved_on": _ds(doc.resolved_on)}
