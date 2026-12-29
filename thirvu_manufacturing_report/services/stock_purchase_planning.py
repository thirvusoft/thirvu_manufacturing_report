"""Stock & Purchase Planning engine.

All quantities are in Stock UOM and are derived from submitted ERPNext documents.
Nothing here writes to the database; document creation lives in the page API.

Verified against ERPNext v16 (16.63) schema; v15 compatible fields only are used
(Stock Reservation Entry, Bin, Sales Order Item, Production Plan Item,
Production Plan Sub Assembly Item, Work Order Item, Material Request Item,
Purchase Order Item, BOM Item, BOM Explosion Item).
See docs/stock_purchase_planning_technical.md for the full field mapping.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

QTY_PREC = 6  # internal precision; rounded to 3 places when returned
DISPLAY_PREC = 3

SO_INACTIVE = ("Draft", "On Hold", "Completed", "Cancelled", "Closed")
PP_INACTIVE = ("Draft", "Completed", "Closed", "Cancelled")
WO_INACTIVE = ("Draft", "Completed", "Stopped", "Closed", "Cancelled")
PO_INACTIVE = ("Draft", "On Hold", "Completed", "Cancelled", "Closed", "Delivered")
MR_INACTIVE = ("Draft", "Stopped", "Cancelled", "Ordered", "Received", "Issued", "Transferred")
SRE_INACTIVE = ("Draft", "Delivered", "Cancelled", "Closed")
REQ_DOCTYPES = ("Sales Order", "Production Plan", "Work Order")
DT_RANK = {"Work Order": 0, "Production Plan": 1, "Sales Order": 2}

STATUS_DEFS = [
	# key, label, colour  (colour is a semantic token used by the UI)
	("purchase_required", "Purchase Required", "red"),
	("new_mr", "New MR Required", "orange"),
	("mr_pending", "MR Pending", "blue"),
	("po_pending", "PO Pending", "blue"),
	("delivery_delay", "Delivery Delay", "red"),
	("excess_mr", "Excess MR", "purple"),
	("excess", "Excess Stock", "purple"),
	("manufacture", "To Manufacture", "gray"),
	("sufficient", "Sufficient Stock", "green"),
]


def _q(v):
	return flt(v, QTY_PREC)


def _r(v):
	return flt(v, DISPLAY_PREC)


def _date(d):
	return getdate(d) if d else None


def _ds(d):
	return str(d)[:10] if d else None


def _in(values):
	"""Tuple usable in `in %(x)s` – never empty."""
	values = tuple(v for v in values if v)
	return values or ("__none__",)


# ---------------------------------------------------------------------------
# filters
# ---------------------------------------------------------------------------
def parse_filters(raw):
	f = frappe.parse_json(raw) if isinstance(raw, str) else dict(raw or {})
	f = frappe._dict(f)
	if not f.get("company"):
		frappe.throw(_("Company is mandatory"))

	def _list(key):
		v = f.get(key)
		if not v:
			return []
		if isinstance(v, str):
			v = frappe.parse_json(v) if v.startswith("[") else [v]
		return sorted({x for x in v if x})

	f.warehouses = _list("warehouses")
	f.sales_orders = _list("sales_orders")
	f.production_plans = _list("production_plans")
	f.work_orders = _list("work_orders")
	f.mode = "order" if f.get("mode") == "order" else "overall"
	f.order_type = f.get("order_type") if f.get("order_type") in REQ_DOCTYPES else None
	f.required_by = _date(f.get("required_by"))
	f.item_code = f.get("item_code") or None
	f.item_group = f.get("item_group") or None
	return f


def cache_signature(f):
	keys = (
		"company",
		"warehouses",
		"sales_orders",
		"production_plans",
		"work_orders",
		"mode",
		"order_type",
		"required_by",
		"item_code",
		"item_group",
	)
	return frappe.as_json({k: str(f.get(k)) if k == "required_by" else f.get(k) for k in keys})


# ---------------------------------------------------------------------------
# engine
# ---------------------------------------------------------------------------
class Planner:
	def __init__(self, filters):
		self.f = parse_filters(filters)
		self.company = self.f.company
		self.today = getdate(nowdate())
		self.warnings = []
		self.lines = []  # demand lines
		self.items = {}
		self.bins = defaultdict(dict)  # item -> warehouse -> bin row
		self.sres = defaultdict(list)  # item -> [sre]
		self.pos = defaultdict(list)
		self.mrs = defaultdict(list)
		self.pending_production = defaultdict(list)
		self.active_docs = set()  # (doctype, name) of every active requirement document
		self.scope_docs = set()
		self.selected = set()

	# ------------------------------------------------------------------ run
	def run(self):
		self.load_warehouses()
		self.load_active_docs()
		self.load_demand()
		self.apply_scope()
		self.load_reservations()
		self.load_production_supply()
		self.explode_unplanned_sales_orders()
		self.load_procurement()
		self.load_items()
		self.load_stock()
		self.build_rows()
		return self

	# --------------------------------------------------------- warehouses
	def load_warehouses(self):
		whs = frappe.get_all(
			"Warehouse",
			filters={"company": self.company, "disabled": 0},
			fields=["name", "is_group", "warehouse_type", "is_rejected_warehouse", "lft", "rgt"],
		)
		leaf = {w.name: w for w in whs if not w.is_group}
		excluded = {}
		for w in leaf.values():
			if w.warehouse_type == "Transit":
				excluded[w.name] = _("Transit warehouse")
			elif cint(w.is_rejected_warehouse):
				excluded[w.name] = _("Rejected warehouse")

		ms = frappe.get_cached_doc("Manufacturing Settings")
		for fld, reason in (("default_wip_warehouse", _("Work-in-progress")), ("default_scrap_warehouse", _("Scrap"))):
			w = ms.get(fld)
			if w in leaf:
				excluded.setdefault(w, reason)

		for wip, scrap in frappe.db.sql(
			"""select wip_warehouse, scrap_warehouse from `tabWork Order`
			where docstatus=1 and company=%s""",
			(self.company,),
		):
			if wip in leaf:
				excluded.setdefault(wip, _("Work-in-progress"))
			if scrap in leaf:
				excluded.setdefault(scrap, _("Scrap"))

		supplier_whs = frappe.db.sql_list(
			"""select distinct supplier_warehouse from `tabPurchase Order`
			where docstatus=1 and company=%s and ifnull(supplier_warehouse,'')!=''""",
			self.company,
		)
		if frappe.db.table_exists("Subcontracting Order"):
			supplier_whs += frappe.db.sql_list(
				"""select distinct supplier_warehouse from `tabSubcontracting Order`
				where docstatus=1 and company=%s and ifnull(supplier_warehouse,'')!=''""",
				self.company,
			)
		for w in supplier_whs:
			if w in leaf:
				excluded.setdefault(w, _("Supplier warehouse"))

		if self.f.warehouses:
			# Explicitly chosen warehouses are honoured (incl. group expansion) even if normally excluded.
			chosen = set()
			for name in self.f.warehouses:
				w = next((x for x in whs if x.name == name), None)
				if not w:
					continue
				if w.is_group:
					chosen |= {x.name for x in leaf.values() if x.lft > w.lft and x.rgt < w.rgt}
				else:
					chosen.add(name)
			self.eligible = chosen
			self.explicit_wh = True
		else:
			self.eligible = set(leaf) - set(excluded)
			self.explicit_wh = False
		self.excluded = {k: v for k, v in excluded.items() if k not in self.eligible}
		self.all_leaf = set(leaf)

	def wh_ok(self, warehouse):
		"""Demand / procurement warehouse filter: only applied when the user chose warehouses."""
		if not self.explicit_wh or not warehouse:
			return True
		return warehouse in self.eligible

	# ------------------------------------------------------- active docs
	def load_active_docs(self):
		c = self.company
		for name in frappe.db.sql_list(
			"select name from `tabSales Order` where docstatus=1 and company=%s and status not in %s",
			(c, SO_INACTIVE),
		):
			self.active_docs.add(("Sales Order", name))
		for name in frappe.db.sql_list(
			"select name from `tabProduction Plan` where docstatus=1 and company=%s and status not in %s",
			(c, PP_INACTIVE),
		):
			self.active_docs.add(("Production Plan", name))
		self.wo_meta = {}
		for wo in frappe.db.sql(
			"""select name, production_item, qty, produced_qty, sales_order, sales_order_item,
				production_plan, production_plan_item, production_plan_sub_assembly_item,
				fg_warehouse, planned_start_date, expected_delivery_date, status, bom_no
			from `tabWork Order` where docstatus=1 and company=%s and status not in %s""",
			(c, WO_INACTIVE),
			as_dict=True,
		):
			self.active_docs.add(("Work Order", wo.name))
			self.wo_meta[wo.name] = wo

		self.selected = (
			{("Sales Order", n) for n in self.f.sales_orders}
			| {("Production Plan", n) for n in self.f.production_plans}
			| {("Work Order", n) for n in self.f.work_orders}
		)

	# ------------------------------------------------------------ demand
	def _line(self, **kw):
		line = frappe._dict(
			{
				"source_type": None,  # doctype that owns the requirement row
				"source": None,
				"source_row": None,
				"kind": "Raw Material",  # Finished Good | Raw Material | Sub-assembly | BOM explosion
				"item_code": None,
				"warehouse": None,
				"required_total": 0,
				"completed": 0,
				"qty": 0,  # outstanding requirement (stock UOM)
				"required_date": None,
				"keys": set(),
				"parent_item": None,
				"customer": None,
				"note": None,
			}
		)
		line.update(kw)
		line.qty = _q(max(0, line.qty))
		return line

	def load_demand(self):
		c = self.company
		# --- Sales Order Items (finished goods / traded goods demand)
		so_rows = frappe.db.sql(
			"""select soi.name, soi.parent, soi.idx, soi.item_code, soi.stock_qty, soi.conversion_factor,
				soi.delivered_qty, soi.produced_qty, soi.work_order_qty, soi.production_plan_qty,
				soi.warehouse, soi.delivery_date, soi.bom_no, so.customer, so.delivery_date as so_date
			from `tabSales Order Item` soi
			join `tabSales Order` so on so.name = soi.parent
			where so.docstatus=1 and so.company=%s and so.status not in %s
				and ifnull(soi.delivered_by_supplier,0)=0 and soi.is_stock_item=1
				and soi.stock_qty > soi.delivered_qty * soi.conversion_factor""",
			(c, SO_INACTIVE),
			as_dict=True,
		)
		self.so_rows = {}
		for r in so_rows:
			delivered = _q(flt(r.delivered_qty) * flt(r.conversion_factor or 1))
			remaining = _q(flt(r.stock_qty) - delivered)
			# portion already handed to production (PP / WO) that is not yet produced
			committed = max(flt(r.production_plan_qty), flt(r.work_order_qty))
			in_production = max(0, committed - flt(r.produced_qty))
			r.remaining = remaining
			r.unplanned = _q(max(0, remaining - in_production))
			self.so_rows[r.name] = r
			self.lines.append(
				self._line(
					source_type="Sales Order",
					source=r.parent,
					source_row=r.name,
					kind="Finished Good",
					item_code=r.item_code,
					warehouse=r.warehouse,
					required_total=r.stock_qty,
					completed=delivered,
					qty=remaining,
					required_date=_date(r.delivery_date or r.so_date),
					keys={("Sales Order", r.parent)},
					customer=r.customer,
					row_idx=r.idx,
				)
			)

		# --- Work Order Items (released raw-material demand)
		for r in frappe.db.sql(
			"""select woi.name, woi.parent, woi.idx, woi.item_code, woi.required_qty, woi.transferred_qty,
				woi.consumed_qty, woi.returned_qty, woi.source_warehouse, woi.is_customer_provided_item,
				wo.skip_transfer, wo.planned_start_date, wo.production_plan, wo.sales_order,
				wo.production_item, wo.source_warehouse as wo_source
			from `tabWork Order Item` woi
			join `tabWork Order` wo on wo.name = woi.parent
			where wo.docstatus=1 and wo.company=%s and wo.status not in %s""",
			(c, WO_INACTIVE),
			as_dict=True,
		):
			issued = flt(r.consumed_qty) if cint(r.skip_transfer) else max(
				flt(r.transferred_qty) - flt(r.returned_qty), flt(r.consumed_qty)
			)
			remaining = flt(r.required_qty) - issued
			if remaining <= 0:
				continue
			if cint(r.is_customer_provided_item):
				continue  # supplied by customer: never purchased
			keys = {("Work Order", r.parent)}
			if r.production_plan:
				keys.add(("Production Plan", r.production_plan))
			if r.sales_order:
				keys.add(("Sales Order", r.sales_order))
			self.lines.append(
				self._line(
					source_type="Work Order",
					source=r.parent,
					source_row=r.name,
					item_code=r.item_code,
					warehouse=r.source_warehouse or r.wo_source,
					required_total=r.required_qty,
					completed=issued,
					qty=remaining,
					required_date=_date(r.planned_start_date),
					keys=keys,
					parent_item=r.production_item,
					row_idx=r.idx,
				)
			)

		# --- Production Plans: only the portion NOT yet converted into Work Orders
		pp_items = frappe.db.sql(
			"""select ppi.name, ppi.parent, ppi.idx, ppi.item_code, ppi.bom_no, ppi.planned_qty, ppi.ordered_qty,
				ppi.include_exploded_items, ppi.warehouse, ppi.planned_start_date, ppi.sales_order,
				pp.for_warehouse, pp.posting_date
			from `tabProduction Plan Item` ppi
			join `tabProduction Plan` pp on pp.name = ppi.parent
			where pp.docstatus=1 and pp.company=%s and pp.status not in %s""",
			(c, PP_INACTIVE),
			as_dict=True,
		)
		sub_rows = frappe.db.sql(
			"""select sa.name, sa.parent, sa.idx, sa.production_item, sa.bom_no, sa.qty, sa.ordered_qty,
				sa.type_of_manufacturing, sa.schedule_date, sa.fg_warehouse, sa.sales_order,
				pp.for_warehouse, pp.posting_date
			from `tabProduction Plan Sub Assembly Item` sa
			join `tabProduction Plan` pp on pp.name = sa.parent
			where pp.docstatus=1 and pp.company=%s and pp.status not in %s""",
			(c, PP_INACTIVE),
			as_dict=True,
		)
		plans_with_sub = {s.parent for s in sub_rows if s.type_of_manufacturing == "In House"}
		self.pp_unconverted = []
		explode = []
		for r in pp_items:
			unconverted = _q(flt(r.planned_qty) - flt(r.ordered_qty))
			if unconverted <= 0:
				continue
			self.pp_unconverted.append((r, unconverted))
			multi = cint(r.include_exploded_items) and r.parent not in plans_with_sub
			keys = {("Production Plan", r.parent)}
			if r.sales_order:
				keys.add(("Sales Order", r.sales_order))
			explode.append(
				dict(
					bom=r.bom_no,
					qty=unconverted,
					multi=multi,
					base=dict(
						source_type="Production Plan",
						source=r.parent,
						source_row=r.name,
						warehouse=r.for_warehouse,
						required_date=_date(r.planned_start_date or r.posting_date),
						keys=keys,
						parent_item=r.item_code,
						note=_("{0} of {1} planned not yet converted to Work Orders").format(
							_r(unconverted), _r(r.planned_qty)
						),
						planned_total=flt(r.planned_qty),
						converted=flt(r.ordered_qty),
					),
				)
			)
		for s in sub_rows:
			if s.type_of_manufacturing != "In House":
				continue
			unconverted = _q(flt(s.qty) - flt(s.ordered_qty))
			if unconverted <= 0:
				continue
			self.pp_unconverted.append((frappe._dict(item_code=s.production_item, parent=s.parent, sales_order=s.sales_order, planned_start_date=s.schedule_date, posting_date=s.posting_date, name=s.name), unconverted))
			keys = {("Production Plan", s.parent)}
			if s.sales_order:
				keys.add(("Sales Order", s.sales_order))
			explode.append(
				dict(
					bom=s.bom_no,
					qty=unconverted,
					multi=False,
					base=dict(
						source_type="Production Plan",
						source=s.parent,
						source_row=s.name,
						warehouse=s.for_warehouse,
						required_date=_date(s.schedule_date or s.posting_date),
						keys=keys,
						parent_item=s.production_item,
						note=_("Sub-assembly: {0} of {1} not yet converted to Work Orders").format(
							_r(unconverted), _r(s.qty)
						),
						planned_total=flt(s.qty),
						converted=flt(s.ordered_qty),
					),
				)
			)
		self._explode(explode)

	def _bom_rows(self, boms, multi):
		boms = tuple({b for b in boms if b})
		if not boms:
			return {}
		if multi:
			rows = frappe.db.sql(
				"""select parent as bom, item_code, qty_consumed_per_unit as per_unit, ifnull(sourced_by_supplier,0) as sbs
				from `tabBOM Explosion Item` where parent in %s and parenttype='BOM'""",
				(boms,),
				as_dict=True,
			)
		else:
			rows = frappe.db.sql(
				"""select bi.parent as bom, bi.item_code, bi.stock_qty / ifnull(nullif(b.quantity,0),1) as per_unit,
					ifnull(bi.sourced_by_supplier,0) as sbs
				from `tabBOM Item` bi join `tabBOM` b on b.name = bi.parent
				where bi.parent in %s and bi.parenttype='BOM'""",
				(boms,),
				as_dict=True,
			)
		out = defaultdict(list)
		for r in rows:
			if not cint(r.sbs):
				out[r.bom].append(r)
		return out

	def _explode(self, requests):
		if not requests:
			return
		missing = [r for r in requests if not r["bom"]]
		if missing:
			defaults = self._default_boms({r["base"]["parent_item"] for r in missing})
			for r in missing:
				r["bom"] = defaults.get(r["base"]["parent_item"])
		single = self._bom_rows([r["bom"] for r in requests if not r["multi"]], False)
		multi = self._bom_rows([r["bom"] for r in requests if r["multi"]], True)
		for req in requests:
			rows = (multi if req["multi"] else single).get(req["bom"]) or []
			if not req["bom"]:
				self.warnings.append(
					_("{0} {1}: no BOM found for {2}; raw-material demand not exploded").format(
						_(req["base"]["source_type"]), req["base"]["source"], req["base"]["parent_item"]
					)
				)
			base = dict(req["base"])
			planned_total = base.pop("planned_total", None)
			base.pop("converted", None)
			kind = base.pop("kind", None) or "Raw Material"
			for b in rows:
				per = flt(b.per_unit)
				qty = _q(per * req["qty"])
				if qty <= 0:
					continue
				total = per * (planned_total if planned_total is not None else req["qty"])
				self.lines.append(
					self._line(
						item_code=b.item_code,
						qty=qty,
						required_total=total,
						completed=max(0, total - qty) if planned_total is not None else 0,
						kind=kind,
						bom=req["bom"],
						**base,
					)
				)

	def _default_boms(self, items):
		items = _in(items)
		boms = {}
		for item, bom in frappe.db.sql(
			"select item, name from `tabBOM` where item in %s and is_active=1 and is_default=1 and docstatus=1",
			(items,),
		):
			boms[item] = bom
		for item, bom in frappe.db.sql("select name, default_bom from `tabItem` where name in %s", (items,)):
			if bom and item not in boms:
				boms[item] = bom
		return boms

	# ------------------------------------------------------------- scope
	def _line_included(self, line):
		f = self.f
		if f.order_type and line.source_type != f.order_type:
			return False
		if f.required_by and line.required_date and line.required_date > f.required_by:
			return False
		if not self.wh_ok(line.warehouse):
			return False
		if f.mode == "order" and not (line["keys"] & self.selected):
			return False
		return True

	def apply_scope(self):
		self.lines = [l for l in self.lines if self._line_included(l)]
		self._refresh_scope_docs()

	def _refresh_scope_docs(self):
		docs = set()
		for l in self.lines:
			docs |= l["keys"]
		if self.f.mode == "order":
			# downstream documents of the selection are part of the selected requirement
			docs = {d for d in docs if d in self.selected or self._downstream_of_selected(d)}
			docs |= self.selected
		self.scope_docs = docs

	def _downstream_of_selected(self, doc):
		dt, name = doc
		if doc in self.selected:
			return True
		if dt == "Work Order":
			wo = self.wo_meta.get(name)
			return bool(
				wo
				and (
					("Sales Order", wo.sales_order) in self.selected
					or ("Production Plan", wo.production_plan) in self.selected
				)
			)
		if dt == "Production Plan":
			sos = self._pp_sales_orders().get(name, set())
			return any(("Sales Order", so) in self.selected for so in sos)
		return False

	def _pp_sales_orders(self):
		if not hasattr(self, "_pp_so"):
			m = defaultdict(set)
			for pp, so in frappe.db.sql(
				"""select parent, sales_order from `tabProduction Plan Sales Order` where docstatus=1
				union select parent, sales_order from `tabProduction Plan Item` where docstatus=1 and ifnull(sales_order,'')!=''"""
			):
				m[pp].add(so)
			self._pp_so = m
		return self._pp_so

	def in_scope(self, doc):
		return doc in self.scope_docs

	# ------------------------------------------------------- reservations
	def load_reservations(self):
		rows = frappe.db.sql(
			"""select name, item_code, warehouse, voucher_type, voucher_no, voucher_detail_no, stock_uom,
				reserved_qty, delivered_qty, transferred_qty, consumed_qty, status,
				from_voucher_type, from_voucher_no,
				(reserved_qty - delivered_qty - transferred_qty - consumed_qty) as outstanding
			from `tabStock Reservation Entry`
			where docstatus=1 and company=%s and status not in %s
				and reserved_qty > delivered_qty + transferred_qty + consumed_qty""",
			(self.company, SRE_INACTIVE),
			as_dict=True,
		)
		for r in rows:
			r.outstanding = _q(r.outstanding)
			doc = (r.voucher_type, r.voucher_no)
			r.eligible = r.warehouse in self.eligible
			r.current = r.eligible and self.in_scope(doc)
			if not r.current:
				if not r.eligible:
					r.reason = _("Warehouse not in planning scope")
				elif doc not in self.active_docs:
					r.reason = _("Reserved for {0} (not an active requirement)").format(_(r.voucher_type))
				else:
					r.reason = _("Reserved for another requirement")
			self.sres[r.item_code].append(r)

	# ------------------------------------------------------ production supply
	def load_production_supply(self):
		"""Open Work Orders / unconverted Production Plan rows are incoming supply for the item they produce."""
		for wo in self.wo_meta.values():
			pending = _q(flt(wo.qty) - flt(wo.produced_qty))
			if pending <= 0:
				continue
			doc = ("Work Order", wo.name)
			keys = {doc}
			if wo.production_plan:
				keys.add(("Production Plan", wo.production_plan))
			if wo.sales_order:
				keys.add(("Sales Order", wo.sales_order))
			applicable = self.f.mode == "overall" or bool(keys & self.scope_docs) or bool(keys & self.selected)
			self.pending_production[wo.production_item].append(
				frappe._dict(doctype="Work Order", name=wo.name, qty=pending, date=_date(wo.expected_delivery_date or wo.planned_start_date), applicable=applicable, status=wo.status)
			)
		for r, unconverted in self.pp_unconverted:
			keys = {("Production Plan", r.parent)}
			if r.sales_order:
				keys.add(("Sales Order", r.sales_order))
			applicable = self.f.mode == "overall" or bool(keys & self.scope_docs) or bool(keys & self.selected)
			self.pending_production[r.item_code].append(
				frappe._dict(doctype="Production Plan", name=r.parent, qty=unconverted, date=_date(r.planned_start_date or r.posting_date), applicable=applicable, status=_("Not converted to WO"))
			)

	# ----------------------------------------------- unplanned SO explosion
	def explode_unplanned_sales_orders(self):
		"""Raw-material demand for manufactured SO items that are neither planned nor covered by FG stock."""
		fg_lines = [l for l in self.lines if l.source_type == "Sales Order" and l.kind == "Finished Good"]
		if not fg_lines:
			return
		fg_items = {l.item_code for l in fg_lines}
		meta = self._item_meta(fg_items)
		boms = self._default_boms(fg_items)
		self.load_stock(fg_items)
		requests = []
		for item in fg_items:
			m = meta.get(item)
			if not m or not self._is_manufactured(m, boms.get(item)):
				continue
			lines = sorted([l for l in fg_lines if l.item_code == item], key=self._priority)
			required = sum(l.qty for l in lines)
			usable = self._usable_stock(item)
			prod = sum(p.qty for p in self.pending_production.get(item, []) if p.applicable)
			shortfall = _q(max(0, required - usable - prod))
			# allocate the shortfall to the lowest-priority lines first (they get covered last)
			for l in reversed(lines):
				if shortfall <= 0:
					break
				so_row = self.so_rows.get(l.source_row)
				take = _q(min(shortfall, so_row.unplanned if so_row else 0))
				if take <= 0:
					continue
				shortfall -= take
				requests.append(
					dict(
						bom=(so_row.bom_no if so_row else None) or boms.get(item),
						qty=take,
						multi=True,
						base=dict(
							source_type="Sales Order",
							source=l.source,
							source_row=l.source_row,
							warehouse=l.warehouse,
							required_date=l.required_date,
							keys=set(l["keys"]),
							parent_item=item,
							customer=l.customer,
							kind="BOM Explosion",
							note=_("Not yet planned: {0} {1} of {2} short after FG stock and open production").format(
								_r(take), m.stock_uom, item
							),
						),
					)
				)
		before = len(self.lines)
		self._explode(requests)
		for l in self.lines[before:]:
			if not self.wh_ok(l.warehouse):
				l.qty = 0
		self.lines = [l for l in self.lines if l.qty > 0]

	def _is_manufactured(self, m, bom):
		has_bom = bool(bom or m.default_bom)
		configured_for_purchase = cint(m.is_purchase_item) and (m.default_material_request_type or "Purchase") == "Purchase"
		return has_bom and not configured_for_purchase

	# --------------------------------------------------------- procurement
	def _link_state(self, keys):
		"""Return (applicable, linked_label, reason) for a PO/MR line with requirement keys."""
		active = {k for k in keys if k in self.active_docs}
		label = ", ".join(f"{dt}: {n}" for dt, n in sorted(keys)) if keys else None
		if not active:
			return True, label, _("Common (not linked to an active requirement)") if not keys else _("Linked document is no longer active — treated as common")
		if active & self.scope_docs:
			return True, label, _("Linked to this requirement")
		return False, label, _("Linked to another requirement")

	def load_procurement(self):
		c = self.company
		mr_rows = frappe.db.sql(
			"""select mri.name, mri.parent, mri.item_code, mri.stock_qty, mri.ordered_qty, mri.qty, mri.uom,
				mri.conversion_factor, mri.warehouse, mri.schedule_date, mri.sales_order, mri.production_plan,
				mr.work_order, mr.transaction_date, mr.status, mr.schedule_date as mr_date
			from `tabMaterial Request Item` mri join `tabMaterial Request` mr on mr.name = mri.parent
			where mr.docstatus=1 and mr.company=%s and mr.material_request_type='Purchase'
				and mr.status not in %s and mri.stock_qty > mri.ordered_qty""",
			(c, MR_INACTIVE),
			as_dict=True,
		)
		mr_keys = {}
		for r in mr_rows:
			keys = set()
			if r.sales_order:
				keys.add(("Sales Order", r.sales_order))
			if r.production_plan:
				keys.add(("Production Plan", r.production_plan))
			if r.work_order:
				keys.add(("Work Order", r.work_order))
			mr_keys[r.name] = keys
			if not self.wh_ok(r.warehouse):
				continue
			r.pending = _q(flt(r.stock_qty) - flt(r.ordered_qty))
			r.applicable, r.linked, r.reason = self._link_state(keys)
			r["keys"] = keys
			self.mrs[r.item_code].append(r)

		po_rows = frappe.db.sql(
			"""select poi.name, poi.parent, poi.item_code, poi.qty, poi.received_qty, poi.conversion_factor,
				poi.stock_qty, poi.uom, poi.warehouse, poi.schedule_date, poi.expected_delivery_date,
				poi.material_request, poi.material_request_item, poi.sales_order, poi.production_plan,
				po.supplier, po.status, po.transaction_date
			from `tabPurchase Order Item` poi join `tabPurchase Order` po on po.name = poi.parent
			where po.docstatus=1 and po.company=%s and po.status not in %s
				and ifnull(po.is_subcontracted,0)=0 and ifnull(poi.delivered_by_supplier,0)=0
				and poi.received_qty < poi.qty""",
			(c, PO_INACTIVE),
			as_dict=True,
		)
		missing_mr = {r.material_request_item for r in po_rows if r.material_request_item and r.material_request_item not in mr_keys}
		if missing_mr:
			for mri, so, pp, wo in frappe.db.sql(
				"""select mri.name, mri.sales_order, mri.production_plan, mr.work_order
				from `tabMaterial Request Item` mri join `tabMaterial Request` mr on mr.name=mri.parent
				where mri.name in %s""",
				(tuple(missing_mr),),
			):
				mr_keys[mri] = {k for k in (("Sales Order", so), ("Production Plan", pp), ("Work Order", wo)) if k[1]}
		for r in po_rows:
			if not self.wh_ok(r.warehouse):
				continue
			keys = set(mr_keys.get(r.material_request_item) or set())
			if r.sales_order:
				keys.add(("Sales Order", r.sales_order))
			if r.production_plan:
				keys.add(("Production Plan", r.production_plan))
			cf = flt(r.conversion_factor) or 1
			r.ordered_stock = _q(flt(r.qty) * cf)
			r.received_stock = _q(flt(r.received_qty) * cf)
			r.pending = _q(r.ordered_stock - r.received_stock)
			r.expected = _date(r.expected_delivery_date or r.schedule_date)
			r.applicable, r.linked, r.reason = self._link_state(keys)
			r["keys"] = keys
			self.pos[r.item_code].append(r)

	# --------------------------------------------------------------- items
	def _item_meta(self, items):
		items = _in(items)
		rows = frappe.db.sql(
			"""select name, item_name, item_group, stock_uom, purchase_uom, is_purchase_item, is_stock_item,
				default_material_request_type, default_bom, disabled, lead_time_days
			from `tabItem` where name in %s""",
			(items,),
			as_dict=True,
		)
		return {r.name: r for r in rows}

	def load_items(self):
		universe = {l.item_code for l in self.lines}
		universe |= {i for i, rows in self.sres.items() if any(r.current for r in rows)}
		for src in (self.pos, self.mrs):
			for i, rows in src.items():
				if any(r.applicable and (r["keys"] & self.scope_docs) for r in rows):
					universe.add(i)
				elif self.f.mode == "overall" and any(r.applicable for r in rows):
					universe.add(i)
		meta = self._item_meta(universe)
		allowed = set(meta)
		if self.f.item_code:
			allowed &= {self.f.item_code}
		if self.f.item_group:
			lft, rgt = frappe.db.get_value("Item Group", self.f.item_group, ["lft", "rgt"]) or (0, 0)
			groups = set(frappe.db.sql_list("select name from `tabItem Group` where lft>=%s and rgt<=%s", (lft, rgt)))
			allowed = {i for i in allowed if meta[i].item_group in groups}
		allowed = {i for i in allowed if cint(meta[i].is_stock_item)}
		self.items = {i: meta[i] for i in allowed}
		self.boms = self._default_boms(allowed)

	def load_stock(self, items=None):
		items = set(items or self.items) - set(self.bins)
		if not items:
			return
		for b in frappe.db.sql(
			"""select item_code, warehouse, actual_qty, reserved_stock, stock_uom
			from `tabBin` where item_code in %s and warehouse in %s""",
			(_in(items), _in(self.all_leaf)),
			as_dict=True,
		):
			self.bins[b.item_code][b.warehouse] = b
		for i in items:
			self.bins.setdefault(i, {})

	def _usable_stock(self, item):
		total = sum(flt(b.actual_qty) for w, b in self.bins.get(item, {}).items() if w in self.eligible)
		other = sum(r.outstanding for r in self.sres.get(item, []) if r.eligible and not r.current)
		return _q(total - other)

	# ------------------------------------------------------------ priority
	@staticmethod
	def _priority(line):
		d = line.required_date or getdate("2999-12-31")
		return (d, DT_RANK.get(line.source_type, 9), line.source or "", cint(line.get("row_idx")), line.source_row or "")

	# --------------------------------------------------------------- rows
	def build_rows(self):
		lines_by_item = defaultdict(list)
		for l in self.lines:
			if l.item_code in self.items:
				lines_by_item[l.item_code].append(l)
		self.rows = []
		self.details = {}
		for item, m in self.items.items():
			self.rows.append(self._build_row(item, m, sorted(lines_by_item.get(item, []), key=self._priority)))

	def _build_row(self, item, m, lines):
		bins = self.bins.get(item, {})
		sres = self.sres.get(item, [])
		warnings = []

		total = _q(sum(flt(b.actual_qty) for w, b in bins.items() if w in self.eligible))
		cur_res = _q(sum(r.outstanding for r in sres if r.current))
		oth_res = _q(sum(r.outstanding for r in sres if r.eligible and not r.current))
		required = _q(sum(l.qty for l in lines))

		mrs = [r for r in self.mrs.get(item, []) if r.applicable]
		pos = [r for r in self.pos.get(item, []) if r.applicable]
		pending_mr = _q(sum(r.pending for r in mrs))
		pending_po = _q(sum(r.pending for r in pos))
		prod = [p for p in self.pending_production.get(item, []) if p.applicable]
		pending_prod = _q(sum(p.qty for p in prod))

		manufactured = self._is_manufactured(m, self.boms.get(item))
		purchasable = bool(cint(m.is_purchase_item)) and not manufactured
		q = plan_quantities(total, cur_res, oth_res, required, pending_mr, pending_po, pending_prod, manufactured, purchasable)
		total_res, available, usable = q.reserved_total, q.available, q.usable
		need, new_mr, excess, excess_mr, to_manufacture = q.need_to_buy, q.new_mr, q.excess, q.excess_mr, q.to_manufacture
		if q.gap > 0 and not manufactured and not purchasable:
			warnings.append(_("Shortfall of {0} but the item is not marked as a purchase item").format(_r(q.gap)))

		# ---- data quality warnings
		for w, b in bins.items():
			if w in self.eligible and flt(b.actual_qty) < 0:
				warnings.append(_("Negative stock of {0} in {1}").format(_r(b.actual_qty), w))
		res_by_wh = defaultdict(float)
		for r in sres:
			res_by_wh[r.warehouse] += r.outstanding
		for w in set(res_by_wh) | {w for w, b in bins.items() if flt(b.reserved_stock)}:
			q = res_by_wh.get(w, 0)
			actual = flt(bins.get(w, {}).get("actual_qty") if bins.get(w) else 0)
			if q - actual > 1e-6:
				warnings.append(_("Reserved {0} exceeds actual stock {1} in {2}").format(_r(q), _r(actual), w))
			bin_res = flt(bins[w].reserved_stock) if bins.get(w) else 0
			if abs(bin_res - q) > 1e-3:
				warnings.append(
					_("Bin reserved stock ({0}) differs from Stock Reservation Entries ({1}) in {2}").format(
						_r(bin_res), _r(q), w
					)
				)

		alloc, delay_qty, delay_docs = self._allocate(item, lines, sres, pos, available)

		flags = {
			"purchase_required": need > 0,
			"new_mr": new_mr > 0,
			"mr_pending": pending_mr > 0,
			"po_pending": pending_po > 0,
			"delivery_delay": delay_qty > 0,
			"excess_mr": excess_mr > 0,
			"excess": excess > 0,
			"manufacture": to_manufacture > 0,
			"sufficient": need == 0 and to_manufacture == 0,
		}
		earliest = next((l.required_date for l in lines if l.required_date), None)
		row = frappe._dict(
			item_code=item,
			item_name=m.item_name,
			item_group=m.item_group,
			stock_uom=m.stock_uom,
			item_type="Manufactured" if manufactured else ("Purchased" if purchasable else "Non-purchase"),
			total_stock=_r(total),
			reserved_current=_r(cur_res),
			reserved_other=_r(oth_res),
			reserved_total=_r(total_res),
			available=_r(available),
			required=_r(required),
			usable=_r(usable),
			pending_mr=_r(pending_mr),
			pending_po=_r(pending_po),
			pending_production=_r(pending_prod),
			need_to_buy=_r(need),
			new_mr=_r(new_mr),
			excess=_r(excess),
			excess_mr=_r(excess_mr),
			to_manufacture=_r(to_manufacture),
			delay_qty=_r(delay_qty),
			required_date=_ds(earliest),
			next_receipt=_ds(min((p.expected for p in pos if p.expected), default=None)),
			flags=flags,
			statuses=[k for k, _l, _c in STATUS_DEFS if flags[k]],
			warnings=warnings,
			sources=sorted({l.source_type for l in lines}),
		)
		self.details[item] = dict(
			lines=lines,
			sres=sres,
			bins=bins,
			mrs=self.mrs.get(item, []),
			pos=self.pos.get(item, []),
			prod=self.pending_production.get(item, []),
			alloc=alloc,
			delay_docs=delay_docs,
			manufactured=manufactured,
			purchasable=purchasable,
		)
		return row

	# --------------------------------------------------------- allocation
	def _allocate(self, item, lines, sres, pos, available):
		"""Deterministic line-level allocation (required date, then WO > PP > SO, then document name).

		Order of supply per line: own reservation -> free stock -> PO linked to the line -> common PO.
		Each pool is consumed once, so common stock / common incoming PO is never counted twice.
		"""
		own = defaultdict(float)
		for r in sres:
			if r.current:
				own[(r.voucher_type, r.voucher_no)] += r.outstanding
		free = max(0.0, available)
		po_pool = sorted(
			[frappe._dict(name=p.parent, row=p.name, left=p.pending, date=p.expected, keys=p["keys"], linked=bool(p["keys"] & self.active_docs)) for p in pos],
			key=lambda p: (p.date or getdate("2999-12-31"), p.name, p.row),
		)
		out = []
		delay_qty = 0.0
		delay_docs = set()
		for prio, l in enumerate(lines, 1):
			need = l.qty
			a = frappe._dict(priority=prio, source_type=l.source_type, source=l.source, kind=l.kind, required_date=_ds(l.required_date), qty=_r(need), own=0, free=0, po_on_time=0, po_late=0, short=0, po_refs=[])
			for key in sorted(l["keys"], key=lambda k: DT_RANK.get(k[0], 9)):
				take = min(need, own.get(key, 0))
				if take > 0:
					own[key] -= take
					need -= take
					a.own += take
			take = min(need, free)
			free -= take
			need -= take
			a.free = take
			for linked_pass in (True, False):
				for p in po_pool:
					if need <= 1e-9:
						break
					if p.left <= 0:
						continue
					if linked_pass and not (p["keys"] & l["keys"]):
						continue
					if not linked_pass and p.linked:
						continue
					take = min(need, p.left)
					p.left -= take
					need -= take
					late = bool(l.required_date and p.date and p.date > l.required_date)
					if late:
						a.po_late += take
						delay_qty += take
						delay_docs.add(p.name)
					else:
						a.po_on_time += take
					a.po_refs.append(dict(name=p.name, qty=_r(take), date=_ds(p.date), late=late))
			a.short = max(0, need)
			for k in ("own", "free", "po_on_time", "po_late", "short"):
				a[k] = _r(a[k])
			out.append(a)
		return out, delay_qty, delay_docs

	# ------------------------------------------------------------ details
	def item_detail(self, item):
		if item not in self.details:
			return None
		d = self.details[item]
		row = next(r for r in self.rows if r.item_code == item)

		# warehouse-wise stock
		cur_by_wh, oth_by_wh = defaultdict(float), defaultdict(float)
		for r in d["sres"]:
			if r.current:
				cur_by_wh[r.warehouse] += r.outstanding
			elif r.eligible:
				oth_by_wh[r.warehouse] += r.outstanding
		warehouses = []
		for w in sorted(set(d["bins"]) | set(cur_by_wh) | set(oth_by_wh)):
			b = d["bins"].get(w)
			actual = flt(b.actual_qty) if b else 0
			eligible = w in self.eligible
			if not actual and not cur_by_wh[w] and not oth_by_wh[w]:
				continue
			warehouses.append(
				dict(
					warehouse=w,
					actual=_r(actual),
					current=_r(cur_by_wh[w]),
					other=_r(oth_by_wh[w]),
					available=_r(actual - cur_by_wh[w] - oth_by_wh[w]) if eligible else 0,
					eligible=eligible,
					reason=None if eligible else self.excluded.get(w, _("Not selected")),
				)
			)

		# requirement per document for reservation context
		req_by_doc = defaultdict(float)
		date_by_doc = {}
		for l in d["lines"]:
			req_by_doc[(l.source_type, l.source)] += l.qty
			if l.required_date:
				date_by_doc[(l.source_type, l.source)] = min(date_by_doc.get((l.source_type, l.source), l.required_date), l.required_date)
		customers = self._customers({r.voucher_no for r in d["sres"] if r.voucher_type == "Sales Order"})

		def sre_dict(r):
			doc = (r.voucher_type, r.voucher_no)
			req = req_by_doc.get(doc, 0)
			return dict(
				name=r.name,
				voucher_type=r.voucher_type,
				voucher_no=r.voucher_no,
				customer=customers.get(r.voucher_no),
				warehouse=r.warehouse,
				required=_r(req),
				reserved=_r(r.outstanding),
				remaining=_r(max(0, req - r.outstanding)),
				required_date=_ds(date_by_doc.get(doc)),
				status=r.status,
				from_voucher=f"{r.from_voucher_type}: {r.from_voucher_no}" if r.from_voucher_no else None,
				reason=r.get("reason"),
			)

		lines = [
			dict(
				source_type=l.source_type,
				source=l.source,
				kind=l.kind,
				parent_item=l.parent_item,
				customer=l.customer,
				warehouse=l.warehouse,
				required_total=_r(l.required_total),
				completed=_r(l.completed),
				remaining=_r(l.qty),
				required_date=_ds(l.required_date),
				chain=[f"{dt}: {n}" for dt, n in sorted(l["keys"], key=lambda k: -DT_RANK.get(k[0], 9))],
				note=l.note,
			)
			for l in d["lines"]
		]
		mrs = [
			dict(
				name=r.parent,
				row=r.name,
				transaction_date=_ds(r.transaction_date),
				schedule_date=_ds(r.schedule_date),
				requested=_r(r.stock_qty),
				ordered=_r(r.ordered_qty),
				pending=_r(r.pending),
				linked=r.linked,
				status=r.status,
				applicable=r.applicable,
				reason=r.reason,
				warehouse=r.warehouse,
			)
			for r in sorted(d["mrs"], key=lambda r: (r.schedule_date or getdate("2999-12-31"), r.parent))
		]
		pos = [
			dict(
				name=r.parent,
				row=r.name,
				supplier=r.supplier,
				ordered=_r(r.ordered_stock),
				received=_r(r.received_stock),
				pending=_r(r.pending),
				expected=_ds(r.expected),
				linked=r.linked,
				material_request=r.material_request,
				status=r.status,
				applicable=r.applicable,
				reason=r.reason,
				late=r.parent in d["delay_docs"],
				warehouse=r.warehouse,
			)
			for r in sorted(d["pos"], key=lambda r: (r.expected or getdate("2999-12-31"), r.parent))
		]
		return dict(
			row=row,
			warehouses=warehouses,
			current_reservations=[sre_dict(r) for r in d["sres"] if r.current],
			other_reservations=[sre_dict(r) for r in d["sres"] if not r.current],
			requirements=lines,
			material_requests=mrs,
			purchase_orders=pos,
			production=[dict(doctype=p.doctype, name=p.name, qty=_r(p.qty), date=_ds(p.date), applicable=p.applicable, status=p.status) for p in d["prod"]],
			allocation=d["alloc"],
			breakdown=self._breakdown(row, d),
		)

	def _customers(self, sos):
		if not sos:
			return {}
		return dict(frappe.db.sql("select name, customer from `tabSales Order` where name in %s", (tuple(sos),)))

	def _breakdown(self, r, d):
		u = r.stock_uom
		order = self.f.mode == "order"
		steps = [
			dict(label=_("Total stock (eligible warehouses)"), value=r.total_stock, formula=_("Σ Bin.actual_qty")),
			dict(label=_("Reserved against other orders"), value=r.reserved_other, formula=_("Σ outstanding SRE outside scope"), sign="-"),
			dict(label=_("Usable stock"), value=r.usable, formula=_("Total stock − Other reserved"), total=True),
			dict(label=_("Required stock"), value=r.required, formula=_("Σ outstanding requirement lines")),
			dict(label=_("Applicable pending PO"), value=r.pending_po, formula=_("Σ (ordered − received) × UOM factor")),
		]
		gap = flt(r.required) - flt(r.usable) - flt(r.pending_po)
		if d["manufactured"]:
			steps.append(dict(label=_("Open production (WO / unconverted PP)"), value=r.pending_production, formula=_("Σ (WO qty − produced) + unconverted PP qty")))
			steps.append(dict(label=_("To manufacture"), value=r.to_manufacture, formula=f"MAX(0, {r.required} − {r.usable} − {r.pending_po} − {r.pending_production})", total=True))
			steps.append(dict(label=_("Need to buy"), value=0, formula=_("Manufactured item — not recommended for purchase"), total=True))
		else:
			steps.append(dict(label=_("Need to buy"), value=r.need_to_buy, formula=f"MAX(0, {r.required} − {r.usable} − {r.pending_po}) = MAX(0, {_r(gap)})", total=True))
		steps += [
			dict(label=_("Applicable pending MR"), value=r.pending_mr, formula=_("Σ (requested − ordered), not counted as incoming stock")),
			dict(label=_("New MR required"), value=r.new_mr, formula=f"MAX(0, {r.need_to_buy} − {r.pending_mr})", total=True),
			dict(
				label=_("Projected surplus against selection") if order else _("Projected excess stock"),
				value=r.excess,
				formula=f"MAX(0, {r.usable} + {r.pending_po}{(' + ' + str(r.pending_production)) if d['manufactured'] else ''} − {r.required})",
				total=True,
			),
			dict(label=_("Excess MR"), value=r.excess_mr, formula=f"MAX(0, {r.pending_mr} − {r.need_to_buy})"),
		]
		return dict(uom=u, steps=steps)

	# ------------------------------------------------------------ summary
	def meta(self):
		return dict(
			company=self.company,
			mode=self.f.mode,
			eligible_warehouses=sorted(self.eligible),
			excluded_warehouses=[dict(warehouse=k, reason=v) for k, v in sorted(self.excluded.items())],
			selected=[dict(doctype=dt, name=n) for dt, n in sorted(self.selected)],
			scope_docs=len(self.scope_docs),
			warnings=self.warnings[:50],
		)


def plan_quantities(total, reserved_current, reserved_other, required, pending_mr, pending_po,
		pending_production=0, manufactured=False, purchasable=True):
	"""Pure planning formulas (spec section 8). All inputs in Stock UOM."""
	total_res = _q(reserved_current + reserved_other)
	available = _q(total - total_res)
	usable = _q(total - reserved_other)  # == available + reserved_current
	gap = _q(max(0, required - usable - pending_po))
	if manufactured:
		to_manufacture, need = _q(max(0, gap - pending_production)), 0
	else:
		to_manufacture, need = 0, (gap if purchasable else 0)
	new_mr = _q(max(0, need - pending_mr))
	excess = _q(max(0, usable + pending_po + (pending_production if manufactured else 0) - required))
	excess_mr = _q(pending_mr) if manufactured else _q(max(0, pending_mr - need))
	return frappe._dict(
		reserved_total=total_res, available=available, usable=usable, gap=gap, need_to_buy=need,
		new_mr=new_mr, excess=excess, excess_mr=excess_mr, to_manufacture=to_manufacture,
	)


def status_defs():
	return [dict(key=k, label=_(l), color=c) for k, l, c in STATUS_DEFS]
