"""Read-only integrity tests for the Sales Order Manufacturing Tracker.

They reconcile what the page returns with the underlying ERPNext documents and check the
calculation invariants (no double allocation, shares add up, no cancelled documents, ...).
Nothing is written, so they are safe on a live site.

Run all checks with a readable report:
    bench --site <site> execute thirvu_manufacturing_report.tests.test_manufacturing_tracker.run
or as unit tests (site must allow tests):
    bench --site <site> run-tests --module thirvu_manufacturing_report.tests.test_manufacturing_tracker
"""

import unittest

import frappe
from frappe.utils import date_diff, flt

M = "thirvu_manufacturing_report.manufacture.page.so_manufacturing_tracker.so_manufacturing_tracker"
VALID_STATUSES = {
	"BOM Missing", "Planning Pending", "Partially Planned", "Work Order Pending", "Material Shortage",
	"Material Request Pending", "Purchase Pending", "Waiting for Materials", "Ready to Produce", "In Production",
	"Ready for Dispatch", "Partially Delivered", "Delivered", "On Hold", "Stopped",
}
VALID_RISKS = {"Ahead of schedule", "On track", "At risk", "Expected delay", "Overdue", "Forecast unavailable", "Delivered", "No commitment date"}


def _data():
	return frappe.get_attr(M + ".get_tracker_data")()


def _sql1(query, args=None):
	return flt(frappe.db.sql(query, args)[0][0])


# --------------------------------------------------------------------------------------------
# checks — each returns a list of problem strings (empty = pass)
# --------------------------------------------------------------------------------------------


def check_rows_match_sales_orders(d):
	expected = set(frappe.db.sql_list("""select soi.name from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		where so.docstatus = 1 and so.status not in ('Closed', 'Cancelled')"""))
	shown = {r["id"] for r in d["rows"]}
	if d["restricted_lines"]:
		return [] if shown <= expected else [f"rows not in open Sales Orders: {shown - expected}"]
	return [] if shown == expected else [f"row set differs: missing {expected - shown}, extra {shown - expected}"]


def check_order_values(d):
	p = []
	for r in d["rows"]:
		soi = frappe.db.get_value("Sales Order Item", r["id"], ["parent", "qty", "delivered_qty", "delivery_date"], as_dict=True)
		if r["sales_order"] != soi.parent or flt(r["qty"]) != flt(soi.qty):
			p.append(f"{r['id']}: SO / qty mismatch")
		dn = _sql1("""select ifnull(sum(dni.qty), 0) from `tabDelivery Note Item` dni join `tabDelivery Note` dn on dn.name = dni.parent
			where dn.docstatus = 1 and dn.is_return = 0 and dni.so_detail = %s""", r["id"])
		if abs(flt(r["delivered"]) - dn) > 1e-6:
			p.append(f"{r['id']}: delivered {r['delivered']} vs Delivery Notes {dn}")
		if r["expected_delivery"] and r["committed"] and r["risk"] != "Delivered" and r["variance"] != date_diff(r["expected_delivery"], r["committed"]):
			p.append(f"{r['id']}: variance arithmetic")
	return p


def check_no_double_allocation(d):
	p, free, given, po_given = [], {}, {}, {}
	for r in d["rows"]:
		for m in r["materials"]:
			free[m["item_code"]] = m["unallocated"]
			given[m["item_code"]] = given.get(m["item_code"], 0) + m["alloc_stock"]
			for x in m["incoming"]:
				k = (x.get("doctype") or "Purchase Order", x["po"], m["item_code"])
				po_given[k] = po_given.get(k, 0) + x["qty"]
	for item, g in given.items():
		if g > free[item] + 1e-6:
			p.append(f"free stock of {item} allocated {g} > {free[item]}")
	for (dt, po, item), g in po_given.items():
		if dt == "Purchase Order":
			pending = _sql1("select ifnull(sum((qty - received_qty) * conversion_factor), 0) from `tabPurchase Order Item` where parent = %s and item_code = %s", (po, item))
		else:
			pending = _sql1("select ifnull(sum((qty - received_qty) * ifnull(nullif(conversion_factor, 0), 1)), 0) from `tabSubcontracting Order Item` where parent = %s and item_code = %s", (po, item))
		if g > pending + 1e-6:
			p.append(f"{dt} {po} {item}: allocated {g} > pending {pending}")
	return p


def check_material_arithmetic(d):
	p = []
	for r in d["rows"]:
		for m in r["materials"]:
			if abs(m["shortage"] - max(m["required"] - m["usable"], 0)) > 1e-6:
				p.append(f"{r['id']} {m['item_code']}: shortage arithmetic")
			stock = _sql1("select ifnull(sum(actual_qty), 0) from tabBin where item_code = %s", m["item_code"])
			if abs(m["actual_stock"] - stock) > 1e-6:
				p.append(f"{r['id']} {m['item_code']}: stock {m['actual_stock']} vs Bin {stock}")
		if r["materials"] and r["ready_lines"] != sum(1 for m in r["materials"] if m["shortage"] <= 1e-9):
			p.append(f"{r['id']}: ready lines")
	return p


def check_operations_and_job_cards(d):
	p = []
	for r in d["rows"]:
		for o in r["operations"]:
			if o["source"] != "Work Order":
				continue
			woo = _sql1("select completed_qty from `tabWork Order Operation` where name = %s", o["row_id"])
			if abs(o["completed_qty"] - woo) > 1e-6:
				p.append(f"{o['work_order']} {o['operation']}: completed {o['completed_qty']} vs WO operation {woo}")
			jc = _sql1("select ifnull(sum(total_completed_qty), 0) from `tabJob Card` where operation_id = %s and docstatus = 1 and ifnull(is_corrective_job_card, 0) = 0", o["row_id"])
			if o["job_cards"] and abs(o["completed_qty"] - jc) > 1e-6:
				p.append(f"{o['work_order']} {o['operation']}: completed {o['completed_qty']} vs submitted Job Cards {jc}")
	return p


def check_production_plan_shares(d):
	"""Every combined plan row must be split over its order lines exactly once (shares add up to 1)."""
	p, by_row = [], {}
	for r in d["rows"]:
		for pr in r["production_plan_rows"]:
			by_row[pr["plan_item"]] = by_row.get(pr["plan_item"], 0) + pr["share"]
			planned = _sql1("select planned_qty from `tabProduction Plan Item` where name = %s", pr["plan_item"])
			if abs(pr["planned"] - planned * pr["share"]) > 1e-3:
				p.append(f"{r['id']}: planned share")
	for row, total in by_row.items():
		if d["restricted_lines"] == 0 and abs(total - 1) > 1e-3:
			p.append(f"Production Plan Item {row}: shares add up to {total}")
	wo_share = {}
	for r in d["rows"]:
		for w in r["work_orders"]:
			wo_share[w["name"]] = wo_share.get(w["name"], 0) + w["share"]
	for wo, total in wo_share.items():
		if d["restricted_lines"] == 0 and total > 1 + 1e-3:
			p.append(f"Work Order {wo} counted {total} times")
	return p


def check_no_cancelled_documents(d):
	p = []
	names = {w["name"] for r in d["rows"] for w in r["work_orders"]}
	if names and frappe.db.count("Work Order", {"name": ["in", list(names)], "docstatus": 2}):
		p.append("cancelled Work Order shown")
	pos = {x["po"] for r in d["rows"] for m in r["materials"] for x in m["incoming"] if (x.get("doctype") or "Purchase Order") == "Purchase Order"}
	if pos and frappe.db.count("Purchase Order", {"name": ["in", list(pos)], "docstatus": 2}):
		p.append("cancelled Purchase Order used as supply")
	return p


def check_indicators(d):
	p = []
	for r in d["rows"]:
		if r["status"] not in VALID_STATUSES:
			p.append(f"{r['id']}: unknown status {r['status']}")
		if r["risk"] not in VALID_RISKS:
			p.append(f"{r['id']}: unknown risk {r['risk']}")
		if r["prod_start"] and r["prod_end"] and r["prod_end"] < r["prod_start"]:
			p.append(f"{r['id']}: production ends before it starts")
		if r["expected_delivery"] and r["prod_end"] and r["risk"] != "Delivered" and r["expected_delivery"] < r["prod_end"]:
			p.append(f"{r['id']}: delivery before production done")
	return p


def check_capacity_not_exceeded(d):
	"""Recompute the schedule and confirm no workstation-day is booked beyond its capacity."""
	ctx_rows = d["rows"]
	if not ctx_rows:
		return []
	from thirvu_manufacturing_report.services import capacity_planning as cap

	planner = cap.CapacityPlanner(set(), 3)
	names = {o.get("workstation") for r in ctx_rows for o in r["operations"] if o.get("workstation")}
	planner.load(names)
	for r in sorted(ctx_rows, key=lambda x: x["priority_rank"]):
		planner.schedule_operations([dict(o) for o in r["operations"]], frappe.utils.nowdate())
	p = []
	for (ws, day), used in planner.used.items():
		lane = planner.lane(ws)
		if used > lane.machines * lane.day_minutes + 1e-6:
			p.append(f"{ws} on {day}: {used} min booked > capacity")
	return p


def check_shop_floor():
	from thirvu_manufacturing_report.services import shop_floor

	d = shop_floor.get_shop_floor()
	p = []
	keys = [a["key"] for a in d["alerts"]]
	if len(keys) != len(set(keys)):
		p.append("duplicate alert keys")
	for w in d["workstations"]:
		if w["good_qty"] < 0 or w["utilisation"] < 0 or w["utilisation"] > 100:
			p.append(f"{w['name']}: invalid output / utilisation")
	if d["telemetry"]:
		p.append("telemetry flag set without a data source")
	return p


CHECKS = [
	check_rows_match_sales_orders, check_order_values, check_no_double_allocation, check_material_arithmetic,
	check_operations_and_job_cards, check_production_plan_shares, check_no_cancelled_documents, check_indicators,
	check_capacity_not_exceeded,
]


def run():
	d = _data()
	total = 0
	for fn in CHECKS:
		problems = fn(d)
		total += len(problems)
		print(f"{'PASS' if not problems else 'FAIL'}  {fn.__name__}" + ("" if not problems else "\n      " + "\n      ".join(problems[:10])))
	problems = check_shop_floor()
	total += len(problems)
	print(f"{'PASS' if not problems else 'FAIL'}  check_shop_floor" + ("" if not problems else "\n      " + "\n      ".join(problems)))
	print(f"\n{len(d['rows'])} order lines checked · {total} problem(s)")
	return total


class TestManufacturingTracker(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.d = _data()

	def _ok(self, fn):
		problems = fn(self.d)
		self.assertFalse(problems, "\n".join(problems))

	def test_rows_match_sales_orders(self):
		self._ok(check_rows_match_sales_orders)

	def test_order_values(self):
		self._ok(check_order_values)

	def test_no_double_allocation(self):
		self._ok(check_no_double_allocation)

	def test_material_arithmetic(self):
		self._ok(check_material_arithmetic)

	def test_operations_and_job_cards(self):
		self._ok(check_operations_and_job_cards)

	def test_production_plan_shares(self):
		self._ok(check_production_plan_shares)

	def test_no_cancelled_documents(self):
		self._ok(check_no_cancelled_documents)

	def test_indicators(self):
		self._ok(check_indicators)

	def test_capacity_not_exceeded(self):
		self._ok(check_capacity_not_exceeded)

	def test_shop_floor(self):
		self.assertFalse(check_shop_floor())
