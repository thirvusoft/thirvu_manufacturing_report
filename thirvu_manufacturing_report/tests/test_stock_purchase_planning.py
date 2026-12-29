"""Tests for the Stock & Purchase Planning engine.

Run:  bench --site <site> execute thirvu_manufacturing_report.tests.test_stock_purchase_planning.run
(or via `bench run-tests --module thirvu_manufacturing_report.tests.test_stock_purchase_planning` on a test site)
"""

import unittest

import frappe
from frappe.utils import getdate

from thirvu_manufacturing_report.services.stock_purchase_planning import Planner, plan_quantities

# Section 10 of the specification: item -> (total, own, other, required, MR, PO) and expected results
SAMPLE = {
	"Cement": ((1000, 300, 400, 800, 50, 100), dict(available=300, need_to_buy=100, new_mr=50, excess=0)),
	"Sand": ((500, 100, 200, 600, 100, 150), dict(available=200, need_to_buy=150, new_mr=50, excess=0)),
	"Chemical": ((300, 50, 100, 150, 0, 0), dict(available=150, need_to_buy=0, new_mr=0, excess=50)),
	"Pigment": ((100, 20, 60, 150, 20, 30), dict(available=20, need_to_buy=80, new_mr=60, excess=0)),
	"Aggregate": ((800, 200, 100, 600, 0, 0), dict(available=500, need_to_buy=0, new_mr=0, excess=100)),
}


def _line(source_type, source, qty, date, keys=None):
	return frappe._dict(
		source_type=source_type, source=source, source_row=source + "-1", kind="Raw Material", qty=qty,
		required_date=getdate(date), keys=keys or {(source_type, source)}, row_idx=1,
	)


def _sre(doc, qty, current=True):
	return frappe._dict(voucher_type=doc[0], voucher_no=doc[1], outstanding=qty, current=current, eligible=True)


def _po(name, qty, date, keys=()):
	return frappe._dict(parent=name, name=name + "-1", pending=qty, expected=getdate(date), keys=set(keys))


class TestFormulas(unittest.TestCase):
	def test_sample_data(self):
		for item, ((total, own, other, req, mr, po), exp) in SAMPLE.items():
			q = plan_quantities(total, own, other, req, mr, po)
			for k, v in exp.items():
				self.assertEqual(q[k], v, f"{item}.{k}")
			self.assertEqual(q.usable, total - other, item)
			self.assertEqual(q.usable, q.available + own, item)

	def test_scenarios(self):
		# stock available without any reservation
		self.assertEqual(plan_quantities(100, 0, 0, 60, 0, 0).excess, 40)
		# fully reserved for current order: usable = total
		self.assertEqual(plan_quantities(100, 100, 0, 100, 0, 0).need_to_buy, 0)
		# fully reserved for other orders: nothing usable
		self.assertEqual(plan_quantities(100, 0, 100, 40, 0, 0).need_to_buy, 40)
		# MR without PO is not incoming stock, only reduces new MR
		q = plan_quantities(0, 0, 0, 50, 50, 0)
		self.assertEqual((q.need_to_buy, q.new_mr), (50, 0))
		# excess MR
		q = plan_quantities(0, 0, 0, 10, 50, 0)
		self.assertEqual((q.need_to_buy, q.excess_mr), (10, 40))
		# PO partially received: only remaining pending counts (caller passes remaining)
		self.assertEqual(plan_quantities(30, 0, 0, 100, 0, 70).need_to_buy, 0)
		# manufactured FG is never recommended for purchase
		q = plan_quantities(0, 0, 0, 10, 0, 0, pending_production=4, manufactured=True, purchasable=False)
		self.assertEqual((q.need_to_buy, q.to_manufacture), (0, 6))
		# non-purchase item: shortfall reported via gap, not need to buy
		q = plan_quantities(0, 0, 0, 10, 0, 0, purchasable=False)
		self.assertEqual((q.need_to_buy, q.gap), (0, 10))
		# negative stock never produces negative recommendations
		q = plan_quantities(-5, 0, 0, 10, 0, 0)
		self.assertEqual((q.need_to_buy, q.excess), (15, 0))


class TestAllocation(unittest.TestCase):
	def planner(self, active=()):
		p = Planner.__new__(Planner)
		p.active_docs = set(active)
		return p

	def test_common_stock_allocated_once_by_date(self):
		a, b = ("Work Order", "WO-A"), ("Work Order", "WO-B")
		p = self.planner([a, b])
		lines = sorted([_line(*b, 60, "2026-12-30"), _line(*a, 60, "2026-12-25")], key=Planner._priority)
		alloc, delay, _docs = p._allocate("X", lines, [], [], available=80)
		self.assertEqual([x.source for x in alloc], ["WO-A", "WO-B"])
		self.assertEqual((alloc[0].free, alloc[1].free, alloc[1].short), (60, 20, 40))

	def test_own_reservation_first_and_not_shared(self):
		a, b = ("Sales Order", "SO-A"), ("Sales Order", "SO-B")
		p = self.planner([a, b])
		lines = [_line(*a, 50, "2026-12-20"), _line(*b, 50, "2026-12-21")]
		alloc, *_ = p._allocate("X", lines, [_sre(b, 30)], [], available=10)
		self.assertEqual((alloc[0].own, alloc[0].free, alloc[0].short), (0, 10, 40))
		self.assertEqual((alloc[1].own, alloc[1].free, alloc[1].short), (30, 0, 20))

	def test_common_po_not_double_counted_and_delay(self):
		a, b = ("Work Order", "WO-A"), ("Work Order", "WO-B")
		p = self.planner([a, b])
		lines = [_line(*a, 40, "2026-12-20"), _line(*b, 40, "2026-12-28")]
		pos = [_po("PO-1", 50, "2026-12-24")]
		alloc, delay, docs = p._allocate("X", lines, [], pos, available=0)
		self.assertEqual(alloc[0].po_late, 40)  # PO arrives after WO-A required date
		self.assertEqual((alloc[1].po_on_time, alloc[1].short), (10, 30))
		self.assertEqual(delay, 40)
		self.assertEqual(docs, {"PO-1"})

	def test_linked_po_reserved_for_its_requirement(self):
		a, b = ("Sales Order", "SO-A"), ("Sales Order", "SO-B")
		p = self.planner([a, b])
		lines = [_line(*a, 20, "2026-12-20"), _line(*b, 20, "2026-12-21")]
		pos = [_po("PO-B", 20, "2026-12-10", keys=[b])]
		alloc, *_ = p._allocate("X", lines, [], pos, available=0)
		self.assertEqual((alloc[0].po_on_time, alloc[0].short), (0, 20))
		self.assertEqual(alloc[1].po_on_time, 20)


def run():
	"""bench execute entry point."""
	suite = unittest.TestSuite()
	for case in (TestFormulas, TestAllocation):
		suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(case))
	res = unittest.TextTestRunner(verbosity=2).run(suite)
	return {"run": res.testsRun, "failures": len(res.failures), "errors": len(res.errors)}
