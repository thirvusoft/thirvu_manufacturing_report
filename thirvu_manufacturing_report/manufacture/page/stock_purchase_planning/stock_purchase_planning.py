"""Stock & Purchase Planning — whitelisted API for the desk page.

All business calculation lives in thirvu_manufacturing_report.services.stock_purchase_planning.
This module handles permissions, caching, server-side filtering / sorting / pagination,
export and draft document creation (always re-validated on the server).
"""

import hashlib

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, now_datetime, nowdate

from thirvu_manufacturing_report.services.stock_purchase_planning import Planner, cache_signature, parse_filters, status_defs

CACHE_TTL = 300
PAGE_SIZES = (25, 50, 100, 200)
QUICK = {
	"all": lambda r: True,
	"purchase_required": lambda r: r.flags["purchase_required"],
	"mr_pending": lambda r: r.flags["mr_pending"],
	"po_pending": lambda r: r.flags["po_pending"],
	"sufficient": lambda r: r.flags["sufficient"],
	"excess": lambda r: r.flags["excess"],
}
CARDS = {
	"total": lambda r: True,
	"reserved": lambda r: flt(r.reserved_total) > 0,
	"purchase_required": lambda r: r.flags["purchase_required"],
	"new_mr": lambda r: r.flags["new_mr"],
	"po_pending": lambda r: r.flags["po_pending"],
	"excess": lambda r: r.flags["excess"],
}
SORTABLE = {
	"item_code", "item_name", "stock_uom", "total_stock", "reserved_current", "reserved_other", "reserved_total",
	"available", "required", "usable", "pending_mr", "pending_po", "need_to_buy", "new_mr", "excess",
	"excess_mr", "required_date", "next_receipt", "to_manufacture", "status",
}
EXPORT_COLUMNS = [
	("item_code", "Item Code"), ("item_name", "Item Name"), ("item_group", "Item Group"), ("stock_uom", "Stock UOM"),
	("item_type", "Item Type"), ("total_stock", "Total Stock"), ("reserved_current", "Reserved Against Current Order"),
	("reserved_other", "Reserved Against Other Orders"), ("reserved_total", "Total Reserved Stock"),
	("available", "Available Stock"), ("required", "Required Stock"), ("usable", "Usable Stock"),
	("pending_mr", "Pending Material Request"), ("pending_po", "Pending Purchase Order"),
	("need_to_buy", "Need to Buy"), ("new_mr", "New MR Required"), ("excess", "Projected Excess Stock"),
	("excess_mr", "Excess MR"), ("to_manufacture", "To Manufacture"), ("required_date", "Required By"),
	("next_receipt", "Next PO Receipt"), ("status", "Status"),
]


# ---------------------------------------------------------------- helpers
def _check_access(company):
	if not (frappe.has_permission("Item", "read") and frappe.has_permission("Bin", "read")):
		frappe.throw(_("Not permitted to view stock planning"), frappe.PermissionError)
	if not frappe.db.exists("Company", company):
		frappe.throw(_("Company {0} not found").format(company))
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	allowed = [d.get("doc") for d in (get_user_permissions().get("Company") or [])]
	if allowed and company not in allowed:
		frappe.throw(_("Not permitted for company {0}").format(company), frappe.PermissionError)


def _planner(filters, force=False):
	f = parse_filters(filters)
	_check_access(f.company)
	key = "spp:" + hashlib.md5(f"{frappe.session.user}|{cache_signature(f)}".encode()).hexdigest()
	cache = frappe.cache()
	if not cint(force):
		hit = cache.get_value(key)
		if hit:
			return hit
	planner = Planner(f).run()
	planner.refreshed_at = str(now_datetime())[:19]
	cache.set_value(key, planner, expires_in_sec=CACHE_TTL)
	return planner


def _status_label(r):
	for s in status_defs():
		if r.flags.get(s["key"]):
			return s["label"]
	return ""


def _filter_rows(planner, view):
	view = frappe._dict(frappe.parse_json(view) if isinstance(view, str) else (view or {}))
	rows = planner.rows
	if view.get("card") in CARDS:
		rows = [r for r in rows if CARDS[view.card](r)]
	rows = [r for r in rows if QUICK.get(view.get("quick") or "all", QUICK["all"])(r)]
	if view.get("status"):
		rows = [r for r in rows if r.flags.get(view.status)]
	if view.get("search"):
		q = view.search.strip().lower()
		rows = [r for r in rows if q in (r.item_code or "").lower() or q in (r.item_name or "").lower() or q in (r.item_group or "").lower()]
	key = view.get("sort") if view.get("sort") in SORTABLE else "need_to_buy"
	desc = (view.get("dir") or "desc") == "desc"
	if key == "status":
		sk = lambda r: _status_label(r)
	elif key in ("item_code", "item_name", "stock_uom", "required_date", "next_receipt"):
		sk = lambda r: (r.get(key) or "") if not desc else (r.get(key) or "")
	else:
		sk = lambda r: flt(r.get(key))
	rows = sorted(rows, key=lambda r: (sk(r), r.item_code), reverse=desc)
	return rows, view


def _counts(rows):
	return {k: sum(1 for r in rows if fn(r)) for k, fn in CARDS.items()}


def _permissions():
	return dict(
		create_mr=bool(frappe.has_permission("Material Request", "create")),
		create_po=bool(frappe.has_permission("Purchase Order", "create")),
		view_mr=bool(frappe.has_permission("Material Request", "read")),
		view_po=bool(frappe.has_permission("Purchase Order", "read")),
		view_sre=bool(frappe.has_permission("Stock Reservation Entry", "read")),
		view_sle=bool(frappe.has_permission("Stock Ledger Entry", "read")),
		export=bool(frappe.has_permission("Item", "export") or frappe.has_permission("Bin", "read")),
	)


# ------------------------------------------------------------------- API
@frappe.whitelist()
def get_defaults():
	company = frappe.defaults.get_user_default("Company") or frappe.db.get_single_value("Global Defaults", "default_company")
	return dict(company=company, statuses=status_defs(), permissions=_permissions(), today=nowdate())


@frappe.whitelist()
def get_report(filters, view=None, force=0):
	planner = _planner(filters, force)
	rows, view = _filter_rows(planner, view)
	page_size = cint(view.get("page_size")) if cint(view.get("page_size")) in PAGE_SIZES else 50
	page = max(cint(view.get("page")), 0)
	pages = max(1, -(-len(rows) // page_size))
	page = min(page, pages - 1)
	return dict(
		rows=rows[page * page_size : (page + 1) * page_size],
		total=len(rows),
		page=page,
		pages=pages,
		page_size=page_size,
		counts=_counts(planner.rows),
		quick_counts={k: sum(1 for r in planner.rows if fn(r)) for k, fn in QUICK.items()},
		meta=planner.meta(),
		refreshed_at=planner.refreshed_at,
		statuses=status_defs(),
		permissions=_permissions(),
	)


@frappe.whitelist()
def get_item_detail(filters, item_code):
	planner = _planner(filters)
	detail = planner.item_detail(item_code)
	if not detail:
		planner = _planner(filters, force=True)
		detail = planner.item_detail(item_code)
	if not detail:
		frappe.throw(_("Item {0} is not part of the current report").format(item_code))
	detail["mode"] = planner.f.mode
	detail["permissions"] = _permissions()
	return detail


@frappe.whitelist()
def export_report(filters, view=None, file_format="Excel", columns=None):
	planner = _planner(filters)
	rows, _view = _filter_rows(planner, view)
	keys = frappe.parse_json(columns) if columns else None
	cols = [c for c in EXPORT_COLUMNS if not keys or c[0] in keys or c[0] in ("item_code", "item_name", "stock_uom")]
	excess_label = _("Projected Surplus (Selection)") if planner.f.mode == "order" else _("Projected Excess Stock")
	header = [excess_label if k == "excess" else _(label) for k, label in cols]
	data = [header]
	for r in rows:
		data.append([", ".join(_status_label_all(r)) if k == "status" else r.get(k) for k, _l in cols])
	stamp = now_datetime().strftime("%Y%m%d-%H%M")
	if (file_format or "").lower() == "csv":
		import csv
		import io

		buf = io.StringIO()
		csv.writer(buf).writerows(data)
		frappe.response["filename"] = f"stock-purchase-planning-{stamp}.csv"
		frappe.response["filecontent"] = buf.getvalue().encode("utf-8-sig")
	else:
		from frappe.utils.xlsxutils import make_xlsx

		frappe.response["filename"] = f"stock-purchase-planning-{stamp}.xlsx"
		frappe.response["filecontent"] = make_xlsx(data, "Stock Purchase Planning").getvalue()
	frappe.response["type"] = "binary"


def _status_label_all(r):
	return [s["label"] for s in status_defs() if r.flags.get(s["key"])]


# ------------------------------------------------------- document creation
def _drafts(doctype, child, items, company):
	return frappe.db.sql_list(
		f"""select distinct p.name from `tab{child}` c join `tab{doctype}` p on p.name = c.parent
		where p.docstatus=0 and p.company=%s and c.item_code in %s order by p.modified desc limit 10""",
		(company, tuple(items)),
	)


def _single_link(planner):
	"""In order-wise mode with exactly one selected document, new documents are linked to it."""
	if planner.f.mode != "order" or len(planner.selected) != 1:
		return None
	return next(iter(planner.selected))


def _target_warehouse(planner, item_code):
	wh = frappe.db.get_value(
		"Item Default", {"parent": item_code, "company": planner.company}, "default_warehouse"
	)
	if wh and wh in planner.eligible:
		return wh
	counts = {}
	for l in planner.details.get(item_code, {}).get("lines", []):
		if l.warehouse in planner.eligible:
			counts[l.warehouse] = counts.get(l.warehouse, 0) + l.qty
	if counts:
		return max(sorted(counts), key=lambda w: counts[w])
	default = frappe.db.get_single_value("Stock Settings", "default_warehouse")
	if default in planner.eligible:
		return default
	return next(iter(sorted(planner.eligible, key=lambda w: (0 if "store" in w.lower() else 1, w))), None)


def _purchase_uom(item_code, stock_uom):
	pu = frappe.db.get_value("Item", item_code, "purchase_uom")
	if pu and pu != stock_uom:
		cf = frappe.db.get_value("UOM Conversion Detail", {"parent": item_code, "uom": pu}, "conversion_factor")
		if flt(cf) > 0:
			return pu, flt(cf)
	return stock_uom, 1.0


def _sched(d):
	today = getdate(nowdate())
	return max(today, getdate(d)) if d else today


@frappe.whitelist(methods=["POST"])
def create_material_request(filters, items, ignore_drafts=0):
	frappe.has_permission("Material Request", "create", throw=True)
	items = frappe.parse_json(items) or []
	if not items:
		frappe.throw(_("Select at least one item"))
	planner = _planner(filters, force=True)  # re-validate on the server
	rows = [r for r in planner.rows if r.item_code in items and flt(r.new_mr) > 0]
	skipped = sorted(set(items) - {r.item_code for r in rows})
	if not rows:
		frappe.throw(_("None of the selected items need a new Material Request (already requested or no purchase requirement)."))
	if not cint(ignore_drafts):
		drafts = _drafts("Material Request", "Material Request Item", [r.item_code for r in rows], planner.company)
		if drafts:
			return dict(confirm=drafts)

	link = _single_link(planner)
	mr = frappe.new_doc("Material Request")
	mr.material_request_type = "Purchase"
	mr.company = planner.company
	mr.transaction_date = nowdate()
	if link and link[0] == "Work Order":
		mr.work_order = link[1]
	for r in rows:
		row = dict(
			item_code=r.item_code,
			qty=flt(r.new_mr),
			stock_uom=r.stock_uom,
			uom=r.stock_uom,
			conversion_factor=1,
			schedule_date=_sched(r.required_date),
			warehouse=_target_warehouse(planner, r.item_code),
		)
		if link and link[0] == "Sales Order":
			row["sales_order"] = link[1]
		if link and link[0] == "Production Plan":
			row["production_plan"] = link[1]
		mr.append("items", row)
	mr.schedule_date = min(d.schedule_date for d in mr.items)
	mr.insert()
	return dict(name=mr.name, skipped=skipped, lines=len(mr.items))


@frappe.whitelist(methods=["POST"])
def create_purchase_order(filters, items, supplier, ignore_drafts=0):
	frappe.has_permission("Purchase Order", "create", throw=True)
	items = frappe.parse_json(items) or []
	if not supplier or not frappe.db.exists("Supplier", {"name": supplier, "disabled": 0}):
		frappe.throw(_("Select an active supplier"))
	planner = _planner(filters, force=True)  # re-validate on the server
	rows = [r for r in planner.rows if r.item_code in items and flt(r.need_to_buy) > 0]
	skipped = sorted(set(items) - {r.item_code for r in rows})
	if not rows:
		frappe.throw(_("None of the selected items have a Need to Buy quantity."))
	if not cint(ignore_drafts):
		drafts = _drafts("Purchase Order", "Purchase Order Item", [r.item_code for r in rows], planner.company)
		if drafts:
			return dict(confirm=drafts)

	link = _single_link(planner)
	po = frappe.new_doc("Purchase Order")
	po.supplier = supplier
	po.company = planner.company
	po.transaction_date = nowdate()
	linked_lines = 0
	for r in rows:
		left = flt(r.need_to_buy)
		mrs = [m for m in planner.details[r.item_code]["mrs"] if m.applicable and m.pending > 0]
		# MRs linked to this requirement first, then common ones; oldest required date first
		mrs.sort(key=lambda m: (0 if (m["keys"] & planner.scope_docs) else 1, m.schedule_date or getdate("2999-12-31"), m.parent))
		for m in mrs:
			if left <= 1e-9:
				break
			take = min(left, m.pending)
			cf = flt(m.conversion_factor) or 1
			po.append(
				"items",
				dict(
					item_code=r.item_code,
					qty=flt(take / cf, 6),
					uom=m.uom or r.stock_uom,
					stock_uom=r.stock_uom,
					conversion_factor=cf,
					warehouse=m.warehouse or _target_warehouse(planner, r.item_code),
					schedule_date=_sched(m.schedule_date or r.required_date),
					material_request=m.parent,
					material_request_item=m.name,
					sales_order=m.sales_order,
					production_plan=m.production_plan,
				),
			)
			left -= take
			linked_lines += 1
		if left > 1e-9:
			uom, cf = _purchase_uom(r.item_code, r.stock_uom)
			row = dict(
				item_code=r.item_code,
				qty=flt(left / cf, 6),
				uom=uom,
				stock_uom=r.stock_uom,
				conversion_factor=cf,
				warehouse=_target_warehouse(planner, r.item_code),
				schedule_date=_sched(r.required_date),
			)
			if link and link[0] == "Sales Order":
				row["sales_order"] = link[1]
			if link and link[0] == "Production Plan":
				row["production_plan"] = link[1]
			po.append("items", row)
	po.schedule_date = min(d.schedule_date for d in po.items)
	po.set_missing_values()
	po.insert()
	return dict(name=po.name, skipped=skipped, lines=len(po.items), linked_lines=linked_lines)
