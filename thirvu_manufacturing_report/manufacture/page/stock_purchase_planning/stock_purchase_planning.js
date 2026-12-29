// Stock & Purchase Planning — render-only client. All quantities are computed on the server.
const SPP_API = "thirvu_manufacturing_report.manufacture.page.stock_purchase_planning.stock_purchase_planning";

frappe.pages["stock-purchase-planning"].on_page_load = function (wrapper) {
	frappe.ui.make_app_page({ parent: wrapper, title: __("Stock & Purchase Planning"), single_column: true });
	wrapper.spp = new StockPurchasePlanning(wrapper);
};
frappe.pages["stock-purchase-planning"].on_page_show = function (wrapper) {
	if (wrapper.spp && wrapper.spp.stale) wrapper.spp.load(true);
};

const SPP_GROUPS = {
	item: __("Item Information"), stock: __("Stock Availability"), req: __("Requirement"),
	proc: __("Procurement"), plan: __("Purchase Planning"), status: __("Status"), actions: __("Actions"),
};
const SPP_COLS = [
	{ key: "item_code", label: __("Item Code"), group: "item", fixed: true },
	{ key: "item_name", label: __("Item Name"), group: "item", fixed: true },
	{ key: "stock_uom", label: __("Stock UOM"), group: "item" },
	{ key: "total_stock", label: __("Total Stock"), group: "stock", num: true, tab: "stock" },
	{ key: "reserved_current", label: __("Reserved · Current"), group: "stock", num: true, tab: "current", tip: __("Reserved against current order") },
	{ key: "reserved_other", label: __("Reserved · Other"), group: "stock", num: true, tab: "other", tip: __("Reserved against other orders") },
	{ key: "reserved_total", label: __("Total Reserved"), group: "stock", num: true, tab: "stock", opt: true },
	{ key: "available", label: __("Available"), group: "stock", num: true, tab: "stock" },
	{ key: "required", label: __("Required"), group: "req", num: true, tab: "req" },
	{ key: "usable", label: __("Usable"), group: "req", num: true, tab: "calc" },
	{ key: "required_date", label: __("Required By"), group: "req", date: true, opt: true, hide: true },
	{ key: "pending_mr", label: __("Pending MR"), group: "proc", num: true, tab: "mr" },
	{ key: "pending_po", label: __("Pending PO"), group: "proc", num: true, tab: "po" },
	{ key: "next_receipt", label: __("Next Receipt"), group: "proc", date: true, opt: true, hide: true },
	{ key: "need_to_buy", label: __("Need to Buy"), group: "plan", num: true, tab: "calc", strong: "red" },
	{ key: "new_mr", label: __("New MR Required"), group: "plan", num: true, tab: "calc", strong: "orange" },
	{ key: "excess", label: __("Projected Excess"), group: "plan", num: true, tab: "calc", strong: "purple" },
	{ key: "excess_mr", label: __("Excess MR"), group: "plan", num: true, tab: "mr", opt: true, hide: true },
	{ key: "to_manufacture", label: __("To Manufacture"), group: "plan", num: true, tab: "calc", opt: true, hide: true },
	{ key: "status", label: __("Status"), group: "status" },
	{ key: "actions", label: "", group: "actions", nosort: true },
];
const SPP_CARDS = [
	{ key: "total", label: __("Total Items"), hint: __("Distinct items in report") },
	{ key: "reserved", label: __("Reserved Items"), hint: __("With active reservations") },
	{ key: "purchase_required", label: __("Purchase Required"), hint: __("Need to buy > 0"), color: "red" },
	{ key: "new_mr", label: __("New MR Required"), hint: __("Not yet requested"), color: "orange" },
	{ key: "po_pending", label: __("Pending PO Items"), hint: __("Outstanding receipts"), color: "blue" },
	{ key: "excess", label: __("Excess Stock Items"), hint: __("Projected surplus"), color: "purple" },
];
const SPP_QUICK = [
	["all", __("All Items")], ["purchase_required", __("Purchase Required")], ["mr_pending", __("MR Pending")],
	["po_pending", __("PO Pending")], ["sufficient", __("Sufficient Stock")], ["excess", __("Excess Stock")],
];
const SPP_TABS = [
	["stock", __("Stock Availability")], ["current", __("Current Order Reservations")], ["other", __("Other Order Reservations")],
	["req", __("Requirements")], ["mr", __("Material Requests")], ["po", __("Purchase Orders")], ["calc", __("Calculation")],
];
const SPP_HIDDEN_KEY = "spp_hidden_cols_v1";
const SPP_FILTER_KEY = "spp_filters_v1";

const sppEsc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
const sppNum = (v) => {
	const n = Number(v || 0);
	if (!n) return '<span class="spp-zero">0</span>';
	return n.toLocaleString(undefined, { maximumFractionDigits: 3 });
};
const sppDate = (d) => (d ? frappe.datetime.str_to_user(d) : "—");
const sppLink = (dt, name) => (name ? `<a class="spp-doc" href="${frappe.utils.get_form_link(dt, name)}" target="_blank" rel="noopener">${sppEsc(name)}</a>` : "—");

class StockPurchasePlanning {
	constructor(wrapper) {
		this.wrapper = wrapper;
		this.page = wrapper.page;
		this.$root = $('<div class="spp"></div>').appendTo($(wrapper).find(".layout-main-section"));
		const saved = JSON.parse(localStorage.getItem(SPP_FILTER_KEY) || "{}");
		this.filters = Object.assign({ mode: "overall", warehouses: [], sales_orders: [], production_plans: [], work_orders: [] }, saved);
		this.view = { quick: "all", card: null, status: "", search: "", sort: "need_to_buy", dir: "desc", page: 0, page_size: 50 };
		this.hidden = new Set(JSON.parse(localStorage.getItem(SPP_HIDDEN_KEY) || "null") || SPP_COLS.filter((c) => c.hide).map((c) => c.key));
		this.selected = new Set();
		this.controls = {};
		frappe.call(`${SPP_API}.get_defaults`).then((r) => {
			this.defaults = r.message;
			this.perms = r.message.permissions;
			this.statuses = r.message.statuses;
			if (!this.filters.company) this.filters.company = r.message.company;
			this.render_shell();
			this.load();
		});
	}

	// ------------------------------------------------------------ shell
	render_shell() {
		this.$root.html(`
			<div class="spp-head">
				<div>
					<div class="spp-title">${__("Stock & Purchase Planning")}</div>
					<div class="spp-sub"><span class="spp-refreshed"></span><span class="spp-scope"></span></div>
				</div>
				<div class="spp-head-actions">
					<button class="btn btn-default btn-sm spp-refresh">${frappe.utils.icon("refresh", "sm")} ${__("Refresh")}</button>
					<div class="dropdown">
						<button class="btn btn-default btn-sm dropdown-toggle" data-toggle="dropdown">${__("Actions")}</button>
						<div class="dropdown-menu dropdown-menu-right spp-actions-menu"></div>
					</div>
					<button class="btn btn-default btn-sm spp-mk-po">${__("Create Purchase Order")}</button>
					<button class="btn btn-primary btn-sm spp-mk-mr">${__("Create Material Request")}</button>
				</div>
			</div>
			<div class="spp-mode">
				<div class="spp-seg" role="tablist">
					<button data-mode="overall">${__("Overall Planning")}</button>
					<button data-mode="order">${__("Order-wise Planning")}</button>
				</div>
				<div class="spp-mode-hint"></div>
			</div>
			<div class="spp-filters">
				<div class="spp-f" data-f="company"></div>
				<div class="spp-f wide" data-f="warehouses"></div>
				<div class="spp-f" data-f="item_group"></div>
				<div class="spp-f" data-f="item_code"></div>
				<div class="spp-f" data-f="order_type"></div>
				<div class="spp-f" data-f="required_by"></div>
				<div class="spp-f" data-f="purchase_status"></div>
			</div>
			<div class="spp-filters spp-orders">
				<div class="spp-f wide" data-f="sales_orders"></div>
				<div class="spp-f wide" data-f="production_plans"></div>
				<div class="spp-f wide" data-f="work_orders"></div>
			</div>
			<div class="spp-cards"></div>
			<div class="spp-card">
				<div class="spp-toolbar">
					<div class="spp-quick"></div>
					<div class="spp-tools">
						<input class="form-control input-xs spp-search" type="search" placeholder="${__("Search item")}">
						<button class="btn btn-default btn-xs spp-clear">${__("Clear Filters")}</button>
						<div class="dropdown">
							<button class="btn btn-default btn-xs dropdown-toggle" data-toggle="dropdown">${__("Columns")}</button>
							<div class="dropdown-menu dropdown-menu-right spp-colmenu"></div>
						</div>
					</div>
				</div>
				<div class="spp-selbar"></div>
				<div class="spp-warnings"></div>
				<div class="spp-scroll"><table class="spp-table"></table></div>
				<div class="spp-foot">
					<div class="spp-count"></div>
					<div class="spp-pager"></div>
				</div>
			</div>
			<div class="spp-drawer-mask"></div>
			<aside class="spp-drawer" aria-hidden="true"></aside>
		`);
		this.make_controls();
		this.bind();
		this.render_mode();
		this.render_colmenu();
		this.render_actions_menu();
	}

	make_controls() {
		const me = this;
		const co = () => me.filters.company;
		const mk = (f, df) => {
			const ctrl = frappe.ui.form.make_control({
				parent: this.$root.find(`[data-f="${f}"]`),
				df: Object.assign({ fieldname: f, onchange: () => me.on_filter(f, ctrl.get_value()) }, df),
				render_input: true,
			});
			if (me.filters[f] != null && me.filters[f] !== "") ctrl.set_value(me.filters[f]);
			ctrl.$wrapper.find(".control-label").addClass("spp-label");
			this.controls[f] = ctrl;
		};
		const multi = (dt, extra) => ({
			fieldtype: "MultiSelectList",
			get_data: (txt) => frappe.db.get_link_options(dt, txt, Object.assign({ company: co() }, extra ? extra() : {})),
		});
		mk("company", { fieldtype: "Link", options: "Company", label: __("Company"), reqd: 1 });
		mk("warehouses", Object.assign({ label: __("Warehouse"), placeholder: __("All eligible") }, multi("Warehouse")));
		mk("item_group", { fieldtype: "Link", options: "Item Group", label: __("Item Group") });
		mk("item_code", { fieldtype: "Link", options: "Item", label: __("Item Code") });
		mk("order_type", { fieldtype: "Select", label: __("Order Type"), options: ["", "Sales Order", "Production Plan", "Work Order"] });
		mk("required_by", { fieldtype: "Date", label: __("Required By Date") });
		mk("purchase_status", {
			fieldtype: "Select", label: __("Purchase Status"),
			options: [{ value: "", label: __("Any") }].concat(this.statuses.map((s) => ({ value: s.key, label: s.label }))),
		});
		mk("sales_orders", Object.assign({ label: __("Sales Order") }, multi("Sales Order", () => ({ docstatus: 1, status: ["not in", ["Closed", "Completed", "On Hold", "Cancelled"]] }))));
		mk("production_plans", Object.assign({ label: __("Production Plan") }, multi("Production Plan", () => ({ docstatus: 1, status: ["not in", ["Closed", "Completed", "Cancelled"]] }))));
		mk("work_orders", Object.assign({ label: __("Work Order") }, multi("Work Order", () => ({ docstatus: 1, status: ["not in", ["Closed", "Completed", "Stopped", "Cancelled"]] }))));
		if (this.view.status) this.controls.purchase_status.set_value(this.view.status);
	}

	on_filter(f, value) {
		if (this._silent) return;
		if (f === "purchase_status") {
			this.view.status = value || "";
			this.view.page = 0;
			return this.load();
		}
		const v = Array.isArray(value) ? value.slice() : value || null;
		if (JSON.stringify(this.filters[f] ?? null) === JSON.stringify(v ?? null)) return;
		this.filters[f] = v;
		this.view.page = 0;
		this.persist();
		clearTimeout(this._ft);
		this._ft = setTimeout(() => this.load(), 250);
	}

	persist() {
		const keep = Object.assign({}, this.filters);
		localStorage.setItem(SPP_FILTER_KEY, JSON.stringify(keep));
	}

	bind() {
		const $r = this.$root;
		$r.on("click", ".spp-seg button", (e) => {
			const mode = $(e.currentTarget).data("mode");
			if (mode === this.filters.mode) return;
			this.filters.mode = mode;
			this.selected.clear();
			this.persist();
			this.render_mode();
			this.view.page = 0;
			this.load();
		});
		$r.on("click", ".spp-refresh", () => this.load(true));
		$r.on("click", ".spp-mk-mr", () => this.create_mr([...this.selected]));
		$r.on("click", ".spp-mk-po", () => this.create_po([...this.selected]));
		$r.on("click", ".spp-clear", () => this.clear_filters());
		$r.on("input", ".spp-search", frappe.utils.debounce((e) => {
			this.view.search = e.target.value;
			this.view.page = 0;
			this.load();
		}, 300));
		$r.on("click", ".spp-qf", (e) => {
			this.view.quick = $(e.currentTarget).data("k");
			this.view.card = null;
			this.view.page = 0;
			this.load();
		});
		$r.on("click", ".spp-kpi", (e) => {
			const k = $(e.currentTarget).data("k");
			this.view.card = this.view.card === k || k === "total" ? null : k;
			this.view.quick = "all";
			this.view.page = 0;
			this.load();
		});
		$r.on("click", "th[data-sort]", (e) => {
			const k = $(e.currentTarget).data("sort");
			this.view.dir = this.view.sort === k && this.view.dir === "desc" ? "asc" : "desc";
			this.view.sort = k;
			this.load();
		});
		$r.on("change", ".spp-colmenu input", (e) => {
			const k = $(e.target).data("k");
			e.target.checked ? this.hidden.delete(k) : this.hidden.add(k);
			localStorage.setItem(SPP_HIDDEN_KEY, JSON.stringify([...this.hidden]));
			this.render_table();
		});
		$r.on("click", ".spp-colmenu", (e) => e.stopPropagation());
		$r.on("change", ".spp-chk-all", (e) => {
			(this.data?.rows || []).forEach((r) => (e.target.checked ? this.selected.add(r.item_code) : this.selected.delete(r.item_code)));
			this.render_table();
		});
		$r.on("change", ".spp-chk", (e) => {
			const k = $(e.target).data("item");
			e.target.checked ? this.selected.add(k) : this.selected.delete(k);
			this.render_selbar();
			$(e.target).closest("tr").toggleClass("sel", e.target.checked);
		});
		$r.on("click", ".spp-open", (e) => {
			e.preventDefault();
			const $t = $(e.currentTarget);
			this.open_drawer($t.data("item"), $t.data("tab") || "stock");
		});
		$r.on("click", ".spp-row-act", (e) => this.row_action($(e.currentTarget).data("act"), $(e.currentTarget).data("item")));
		$r.on("click", ".spp-page", (e) => {
			this.view.page = +$(e.currentTarget).data("p");
			this.load();
		});
		$r.on("change", ".spp-psize", (e) => {
			this.view.page_size = +e.target.value;
			this.view.page = 0;
			this.load();
		});
		$r.on("click", ".spp-drawer-mask, .spp-dclose", () => this.close_drawer());
		$r.on("click", ".spp-dtab", (e) => this.show_tab($(e.currentTarget).data("t")));
		$r.on("click", ".spp-selclear", () => {
			this.selected.clear();
			this.render_table();
		});
		$(document).on("keydown.spp", (e) => {
			if (e.key === "Escape" && this.$root.find(".spp-drawer").hasClass("open")) this.close_drawer();
		});
	}

	render_mode() {
		const order = this.filters.mode === "order";
		this.$root.find(".spp-seg button").each((_i, b) => $(b).toggleClass("active", $(b).data("mode") === this.filters.mode));
		this.$root.find(".spp-orders").toggle(order);
		this.$root.find(".spp-mode-hint").text(order
			? __("Select one or more Sales Orders, Production Plans or Work Orders. Downstream documents are included automatically.")
			: __("All active, incomplete Sales Orders, Production Plans and Work Orders in the company."));
	}

	render_colmenu() {
		this.$root.find(".spp-colmenu").html(
			SPP_COLS.filter((c) => !c.fixed && c.key !== "actions").map((c) =>
				`<label class="dropdown-item spp-colopt"><input type="checkbox" data-k="${c.key}" ${this.hidden.has(c.key) ? "" : "checked"}> ${sppEsc(c.label)} <span class="text-muted small">${sppEsc(SPP_GROUPS[c.group])}</span></label>`
			).join("")
		);
	}

	render_actions_menu() {
		const p = this.perms || {};
		const items = [
			p.view_mr && ["view_mr", __("View Material Requests")],
			p.view_po && ["view_po", __("View Purchase Orders")],
			p.view_sre && ["view_sre", __("View Stock Reservations")],
			p.view_sle && ["view_sle", __("View Stock Ledger")],
			"-",
			p.export && ["xlsx", __("Export Excel")],
			p.export && ["csv", __("Export CSV")],
			"-",
			["refresh", __("Refresh Report")],
		].filter(Boolean);
		const $m = this.$root.find(".spp-actions-menu").html(items.map((i) => (i === "-" ? '<div class="dropdown-divider"></div>' : `<a class="dropdown-item" data-a="${i[0]}">${i[1]}</a>`)).join(""));
		$m.on("click", "a", (e) => this.menu_action($(e.currentTarget).data("a")));
		this.$root.find(".spp-mk-mr").toggle(!!p.create_mr);
		this.$root.find(".spp-mk-po").toggle(!!p.create_po);
	}

	clear_filters() {
		this._silent = true;
		["warehouses", "item_group", "item_code", "order_type", "required_by", "purchase_status", "sales_orders", "production_plans", "work_orders"].forEach((f) => {
			const c = this.controls[f];
			c.set_value(c.df.fieldtype === "MultiSelectList" ? [] : "");
			this.filters[f] = Array.isArray(this.filters[f]) ? [] : null;
		});
		setTimeout(() => (this._silent = false), 50);
		Object.assign(this.view, { quick: "all", card: null, status: "", search: "", page: 0 });
		this.$root.find(".spp-search").val("");
		this.persist();
		this.load();
	}

	// ------------------------------------------------------------- data
	args() {
		const f = Object.assign({}, this.filters);
		if (f.mode !== "order") {
			f.sales_orders = [];
			f.production_plans = [];
			f.work_orders = [];
		}
		return { filters: f, view: this.view };
	}

	load(force) {
		if (!this.filters.company) return this.render_empty(__("Select a company to begin."));
		if (this.filters.mode === "order" && !["sales_orders", "production_plans", "work_orders"].some((k) => (this.filters[k] || []).length)) {
			this.data = null;
			this.render_cards({});
			return this.render_empty(__("Select at least one Sales Order, Production Plan or Work Order to see order-wise planning."), "order");
		}
		this.stale = false;
		const seq = (this._seq = (this._seq || 0) + 1);
		this.render_skeleton();
		const a = this.args();
		return frappe
			.call({ method: `${SPP_API}.get_report`, args: { filters: a.filters, view: a.view, force: force ? 1 : 0 } })
			.then((r) => {
				if (seq !== this._seq) return;
				this.data = r.message;
				this.view.page = this.data.page;
				this.perms = this.data.permissions;
				this.render_all();
			})
			.catch(() => {
				if (seq !== this._seq) return;
				this.render_empty(__("Could not load the report. Check your permissions and try Refresh."), "error");
			});
	}

	render_all() {
		const d = this.data;
		const m = d.meta;
		this.$root.find(".spp-refreshed").text(`${__("Last refreshed")} ${frappe.datetime.str_to_user(d.refreshed_at)}`);
		const exc = m.excluded_warehouses.map((w) => `${w.warehouse} (${w.reason})`).join(", ");
		this.$root.find(".spp-scope").html(` · <span title="${sppEsc(m.eligible_warehouses.join(", "))}">${m.eligible_warehouses.length} ${__("eligible warehouses")}</span>${exc ? ` · <span class="spp-muted" title="${sppEsc(exc)}">${m.excluded_warehouses.length} ${__("excluded")}</span>` : ""}`);
		this.render_cards(d.counts);
		this.render_quick();
		this.render_table();
		this.render_footer();
		this.render_warnings();
	}

	render_cards(counts) {
		this.$root.find(".spp-cards").html(SPP_CARDS.map((c) => `
			<button class="spp-kpi ${c.color ? "c-" + c.color : ""} ${this.view.card === c.key ? "active" : ""}" data-k="${c.key}">
				<span class="v">${counts[c.key] ?? "—"}</span>
				<span class="l">${c.label}</span>
				<span class="h">${c.hint}</span>
			</button>`).join(""));
	}

	render_quick() {
		const qc = this.data?.quick_counts || {};
		this.$root.find(".spp-quick").html(SPP_QUICK.map(([k, l]) =>
			`<button class="spp-qf ${this.view.quick === k && !this.view.card ? "active" : ""}" data-k="${k}">${l}<span>${qc[k] ?? ""}</span></button>`).join(""));
	}

	visible_cols() {
		return SPP_COLS.filter((c) => !this.hidden.has(c.key));
	}

	render_table() {
		if (!this.data) return;
		const cols = this.visible_cols();
		const order = this.filters.mode === "order";
		const groups = [];
		cols.forEach((c) => {
			const g = groups[groups.length - 1];
			if (g && g.key === c.group) g.span++;
			else groups.push({ key: c.group, span: 1 });
		});
		const label = (c) => (c.key === "excess" && order ? __("Projected Surplus") : c.key === "reserved_current" && !order ? __("Reserved · In Scope") : c.label);
		const sortIcon = (c) => (this.view.sort === c.key ? `<i class="spp-sort">${this.view.dir === "desc" ? "▾" : "▴"}</i>` : "");
		const rows = this.data.rows;
		const allSel = rows.length && rows.every((r) => this.selected.has(r.item_code));
		const head = `
			<thead>
				<tr class="spp-grp"><th class="fz fz0"></th>${groups.map((g, i) => `<th colspan="${g.span}" class="${i === 0 ? "fz fz1 grp-item" : ""} g-${g.key}">${SPP_GROUPS[g.key]}</th>`).join("")}</tr>
				<tr class="spp-cols">
					<th class="fz fz0 spp-ck"><input type="checkbox" class="spp-chk-all" ${allSel ? "checked" : ""} aria-label="${__("Select all")}"></th>
					${cols.map((c) => `<th class="${c.num ? "num" : ""} ${c.key === "item_code" ? "fz fz1" : ""} ${c.key === "item_name" ? "fz fz2" : ""}" ${c.nosort ? "" : `data-sort="${c.key}"`} title="${sppEsc(c.tip || "")}">${sppEsc(label(c))}${sortIcon(c)}</th>`).join("")}
				</tr>
			</thead>`;
		const body = rows.length ? rows.map((r) => this.row_html(r, cols)).join("") : `<tr><td colspan="${cols.length + 1}" class="spp-empty-row">${__("No items match the current filters.")}</td></tr>`;
		this.$root.find(".spp-table").html(head + `<tbody>${body}</tbody>`);
		this.render_selbar();
	}

	row_html(r, cols) {
		const sel = this.selected.has(r.item_code);
		const cell = (c) => {
			const cls = [c.num ? "num" : "", c.key === "item_code" ? "fz fz1" : "", c.key === "item_name" ? "fz fz2" : ""].join(" ");
			let v;
			if (c.key === "item_code") v = `<a class="spp-open spp-item" data-item="${sppEsc(r.item_code)}" data-tab="stock">${sppEsc(r.item_code)}</a>${r.warnings.length ? ` <span class="spp-warn-dot" title="${sppEsc(r.warnings.join("\n"))}">!</span>` : ""}`;
			else if (c.key === "item_name") v = `<div class="spp-name" title="${sppEsc(r.item_name)}">${sppEsc(r.item_name)}</div><div class="spp-type">${sppEsc(__(r.item_type))}</div>`;
			else if (c.key === "status") v = this.status_html(r);
			else if (c.key === "actions") v = this.row_menu(r);
			else if (c.date) v = sppDate(r[c.key]);
			else if (c.num) {
				const n = Number(r[c.key] || 0);
				const strong = c.strong && n > 0 ? `t-${c.strong}` : "";
				const neg = n < 0 ? "t-red" : "";
				v = n && c.tab ? `<a class="spp-open spp-q ${strong} ${neg}" data-item="${sppEsc(r.item_code)}" data-tab="${c.tab}">${sppNum(n)}</a>` : `<span class="${neg}">${sppNum(n)}</span>`;
			} else v = sppEsc(r[c.key]);
			return `<td class="${cls}">${v}</td>`;
		};
		return `<tr class="${sel ? "sel" : ""}"><td class="fz fz0 spp-ck"><input type="checkbox" class="spp-chk" data-item="${sppEsc(r.item_code)}" ${sel ? "checked" : ""}></td>${cols.map(cell).join("")}</tr>`;
	}

	status_html(r) {
		const defs = Object.fromEntries(this.statuses.map((s) => [s.key, s]));
		const keys = r.statuses.filter((k) => k !== "sufficient" || r.statuses.length === 1);
		return `<div class="spp-statuses">${keys.map((k) => `<span class="spp-st s-${defs[k].color}"><i></i>${sppEsc(defs[k].label)}</span>`).join("")}</div>`;
	}

	row_menu(r) {
		const p = this.perms;
		const it = sppEsc(r.item_code);
		const opts = [
			`<a class="dropdown-item spp-row-act" data-act="detail" data-item="${it}">${__("View details")}</a>`,
			p.create_mr && Number(r.new_mr) > 0 && `<a class="dropdown-item spp-row-act" data-act="mr" data-item="${it}">${__("Create Material Request")}</a>`,
			p.create_po && Number(r.need_to_buy) > 0 && `<a class="dropdown-item spp-row-act" data-act="po" data-item="${it}">${__("Create Purchase Order")}</a>`,
			p.view_sle && `<a class="dropdown-item spp-row-act" data-act="sle" data-item="${it}">${__("Stock Ledger")}</a>`,
			p.view_sre && `<a class="dropdown-item spp-row-act" data-act="sre" data-item="${it}">${__("Stock Reservations")}</a>`,
		].filter(Boolean).join("");
		return `<div class="dropdown"><button class="btn btn-xs spp-dots" data-toggle="dropdown" aria-label="${__("Actions")}">⋯</button><div class="dropdown-menu dropdown-menu-right">${opts}</div></div>`;
	}

	render_selbar() {
		const n = this.selected.size;
		this.$root.find(".spp-selbar").html(n ? `<span>${__("{0} item(s) selected", [n])}</span><a class="spp-selclear">${__("Clear selection")}</a>` : "").toggleClass("show", !!n);
	}

	render_footer() {
		const d = this.data;
		const from = d.total ? d.page * d.page_size + 1 : 0;
		const to = Math.min(d.total, (d.page + 1) * d.page_size);
		this.$root.find(".spp-count").html(`${__("{0}–{1} of {2} items", [from, to, d.total])} · <span class="spp-muted">${__("Quantities in Stock UOM per item")}</span>`);
		const pages = [];
		const add = (p) => pages.push(`<button class="spp-page ${p === d.page ? "active" : ""}" data-p="${p}">${p + 1}</button>`);
		for (let p = 0; p < d.pages; p++) {
			if (p === 0 || p === d.pages - 1 || Math.abs(p - d.page) <= 1) add(p);
			else if (pages[pages.length - 1] !== "…") pages.push("…");
		}
		this.$root.find(".spp-pager").html(`
			<select class="spp-psize form-control input-xs">${[25, 50, 100, 200].map((s) => `<option ${s === d.page_size ? "selected" : ""}>${s}</option>`).join("")}</select>
			<button class="spp-page" data-p="${Math.max(0, d.page - 1)}" ${d.page === 0 ? "disabled" : ""}>‹</button>
			${pages.map((p) => (p === "…" ? '<span class="spp-muted">…</span>' : p)).join("")}
			<button class="spp-page" data-p="${Math.min(d.pages - 1, d.page + 1)}" ${d.page >= d.pages - 1 ? "disabled" : ""}>›</button>`);
	}

	render_warnings() {
		const w = this.data.meta.warnings || [];
		this.$root.find(".spp-warnings").html(w.length ? `<details><summary>${__("{0} data warning(s)", [w.length])}</summary><ul>${w.map((x) => `<li>${sppEsc(x)}</li>`).join("")}</ul></details>` : "");
	}

	render_skeleton() {
		const bar = '<td><span class="spp-sk"></span></td>';
		this.$root.find(".spp-table").html(`<tbody>${Array.from({ length: 8 }, () => `<tr class="spp-skrow">${bar.repeat(10)}</tr>`).join("")}</tbody>`);
		this.$root.find(".spp-cards .v").html('<span class="spp-sk sm"></span>');
	}

	render_empty(msg, kind) {
		this.$root.find(".spp-table").html(`<tbody><tr><td class="spp-empty-row"><div class="spp-empty ${kind || ""}">${sppEsc(msg)}</div></td></tr></tbody>`);
		this.$root.find(".spp-count, .spp-pager, .spp-warnings").empty();
	}

	// ----------------------------------------------------------- actions
	menu_action(a) {
		const items = [...this.selected];
		const itemFilter = items.length ? { item_code: ["in", items] } : {};
		const co = { company: this.filters.company };
		if (a === "refresh") return this.load(true);
		if (a === "xlsx" || a === "csv") return this.export(a === "csv" ? "CSV" : "Excel");
		if (a === "view_mr") return frappe.set_route("List", "Material Request", Object.assign({ material_request_type: "Purchase", docstatus: 1 }, co, items.length === 1 ? { item_code: items[0] } : {}));
		if (a === "view_po") return frappe.set_route("List", "Purchase Order", Object.assign({ docstatus: 1 }, co, items.length === 1 ? { item_code: items[0] } : {}));
		if (a === "view_sre") return frappe.set_route("List", "Stock Reservation Entry", Object.assign({ docstatus: 1 }, co, itemFilter));
		if (a === "view_sle") return frappe.set_route("query-report", "Stock Ledger", Object.assign({}, co, items.length === 1 ? { item_code: items[0] } : {}));
	}

	row_action(act, item) {
		if (act === "detail") return this.open_drawer(item, "stock");
		if (act === "mr") return this.create_mr([item]);
		if (act === "po") return this.create_po([item]);
		if (act === "sle") return frappe.set_route("query-report", "Stock Ledger", { company: this.filters.company, item_code: item });
		if (act === "sre") return frappe.set_route("List", "Stock Reservation Entry", { item_code: item, docstatus: 1 });
	}

	export(fmt) {
		const a = this.args();
		open_url_post(`/api/method/${SPP_API}.export_report`, {
			filters: JSON.stringify(a.filters),
			view: JSON.stringify(Object.assign({}, a.view, { page: 0 })),
			file_format: fmt,
			columns: JSON.stringify(this.visible_cols().map((c) => c.key)),
		});
	}

	rows_for(items) {
		const by = Object.fromEntries((this.data?.rows || []).map((r) => [r.item_code, r]));
		return items.map((i) => by[i]).filter(Boolean);
	}

	create_mr(items) {
		if (!items.length) return frappe.msgprint(__("Select one or more items in the table first."));
		const rows = this.rows_for(items).filter((r) => Number(r.new_mr) > 0);
		const skip = items.length - rows.length;
		const d = new frappe.ui.Dialog({
			title: __("Create Material Request"),
			fields: [{ fieldtype: "HTML", fieldname: "preview" }],
			primary_action_label: __("Create Draft"),
			primary_action: () => {
				d.hide();
				this.call_create("create_material_request", { items }, "Material Request");
			},
		});
		d.fields_dict.preview.$wrapper.html(this.preview_html(rows, "new_mr", __("New MR Qty"), skip,
			__("Only the New MR Required quantity is requested; quantities already on pending Material Requests are not requested again. Quantities are re-validated on the server.")));
		d.show();
	}

	create_po(items) {
		if (!items.length) return frappe.msgprint(__("Select one or more items in the table first."));
		const rows = this.rows_for(items).filter((r) => Number(r.need_to_buy) > 0);
		const skip = items.length - rows.length;
		const d = new frappe.ui.Dialog({
			title: __("Create Purchase Order"),
			fields: [
				{ fieldtype: "Link", fieldname: "supplier", options: "Supplier", label: __("Supplier"), reqd: 1, get_query: () => ({ filters: { disabled: 0 } }) },
				{ fieldtype: "HTML", fieldname: "preview" },
			],
			primary_action_label: __("Create Draft"),
			primary_action: (v) => {
				d.hide();
				this.call_create("create_purchase_order", { items, supplier: v.supplier }, "Purchase Order");
			},
		});
		d.fields_dict.preview.$wrapper.html(this.preview_html(rows, "need_to_buy", __("Need to Buy"), skip,
			__("Pending Material Requests are linked to the Purchase Order lines first; any remaining quantity is added as unlinked lines. A draft is created for your review.")));
		d.show();
	}

	preview_html(rows, key, label, skip, note) {
		return `<div class="spp-preview">
			<table class="table table-sm"><thead><tr><th>${__("Item")}</th><th class="text-right">${label}</th><th>${__("UOM")}</th><th class="text-right">${__("Pending MR")}</th></tr></thead>
			<tbody>${rows.map((r) => `<tr><td>${sppEsc(r.item_code)}<div class="text-muted small">${sppEsc(r.item_name)}</div></td><td class="text-right">${sppNum(r[key])}</td><td>${sppEsc(r.stock_uom)}</td><td class="text-right">${sppNum(r.pending_mr)}</td></tr>`).join("") || `<tr><td colspan="4" class="text-muted">${__("No selected item has a quantity to order.")}</td></tr>`}</tbody></table>
			${skip ? `<div class="text-muted small">${__("{0} selected item(s) skipped — nothing to order.", [skip])}</div>` : ""}
			<div class="text-muted small">${note}</div></div>`;
	}

	call_create(method, extra, doctype, ignore_drafts) {
		const a = this.args();
		frappe.call({
			method: `${SPP_API}.${method}`,
			args: Object.assign({ filters: a.filters, ignore_drafts: ignore_drafts ? 1 : 0 }, extra),
			freeze: true,
			freeze_message: __("Re-validating quantities…"),
		}).then((r) => {
			const m = r.message;
			if (m.confirm) {
				return frappe.confirm(
					__("Draft {0} already exist for these items: {1}. Create another draft anyway?", [__(doctype), m.confirm.join(", ")]),
					() => this.call_create(method, extra, doctype, true)
				);
			}
			this.selected.clear();
			this.stale = true;
			frappe.show_alert({ message: __("{0} {1} created as draft", [__(doctype), m.name]), indicator: "green" });
			frappe.set_route("Form", doctype, m.name);
		});
	}

	// ------------------------------------------------------------ drawer
	open_drawer(item, tab) {
		const $d = this.$root.find(".spp-drawer");
		this.$root.find(".spp-drawer-mask").addClass("open");
		$d.addClass("open").attr("aria-hidden", "false").html(`<div class="spp-dhead"><div><div class="spp-dtitle">${sppEsc(item)}</div></div><button class="btn btn-xs spp-dclose" aria-label="${__("Close")}">✕</button></div><div class="spp-dbody"><span class="spp-sk"></span><span class="spp-sk"></span><span class="spp-sk"></span></div>`);
		this._tab = tab;
		frappe.call({ method: `${SPP_API}.get_item_detail`, args: { filters: this.args().filters, item_code: item } })
			.then((r) => {
				this.detail = r.message;
				this.render_drawer();
			})
			.catch(() => $d.find(".spp-dbody").html(`<div class="spp-empty error">${__("Could not load item details.")}</div>`));
	}

	close_drawer() {
		this.$root.find(".spp-drawer").removeClass("open").attr("aria-hidden", "true");
		this.$root.find(".spp-drawer-mask").removeClass("open");
	}

	render_drawer() {
		const d = this.detail;
		const r = d.row;
		const order = d.mode === "order";
		const counts = { current: d.current_reservations.length, other: d.other_reservations.length, req: d.requirements.length, mr: d.material_requests.length, po: d.purchase_orders.length };
		const kv = (l, v, cls) => `<div class="spp-kv ${cls || ""}"><span>${l}</span><b>${sppNum(v)}</b></div>`;
		this.$root.find(".spp-drawer").html(`
			<div class="spp-dhead">
				<div>
					<div class="spp-dtitle">${sppLink("Item", r.item_code)} <span class="spp-muted">· ${sppEsc(r.stock_uom)}</span></div>
					<div class="spp-dsub">${sppEsc(r.item_name)} · ${sppEsc(r.item_group)} · ${sppEsc(__(r.item_type))}</div>
					<div class="spp-dstatus">${this.status_html(r)}</div>
				</div>
				<button class="btn btn-xs spp-dclose" aria-label="${__("Close")}">✕</button>
			</div>
			<div class="spp-dkpis">
				${kv(__("Required"), r.required)}${kv(__("Usable"), r.usable)}${kv(__("Pending PO"), r.pending_po)}
				${kv(__("Need to Buy"), r.need_to_buy, Number(r.need_to_buy) > 0 ? "t-red" : "")}${kv(__("New MR"), r.new_mr, Number(r.new_mr) > 0 ? "t-orange" : "")}
				${kv(order ? __("Surplus") : __("Excess"), r.excess, Number(r.excess) > 0 ? "t-purple" : "")}
			</div>
			${r.warnings.length ? `<div class="spp-dwarn">${r.warnings.map((w) => `<div>⚠ ${sppEsc(w)}</div>`).join("")}</div>` : ""}
			<div class="spp-dtabs">${SPP_TABS.map(([k, l]) => `<button class="spp-dtab" data-t="${k}">${l}${counts[k] != null ? `<span>${counts[k]}</span>` : ""}</button>`).join("")}</div>
			<div class="spp-dbody"></div>`);
		this.show_tab(this._tab);
	}

	show_tab(t) {
		this._tab = t;
		const d = this.detail;
		this.$root.find(".spp-dtab").each((_i, b) => $(b).toggleClass("active", $(b).data("t") === t));
		const tbl = (heads, rows, empty) => rows.length
			? `<div class="spp-dtable-wrap"><table class="spp-dtable"><thead><tr>${heads.map((h) => `<th class="${h[1] ? "num" : ""}">${h[0]}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
			: `<div class="spp-empty sm">${empty}</div>`;
		const td = (v, num, cls) => `<td class="${num ? "num" : ""} ${cls || ""}">${v}</td>`;
		let html = "";
		if (t === "stock") {
			html = this.alloc_bar(d.row) + tbl(
				[[__("Warehouse")], [__("Actual"), 1], [__("Current Reserved"), 1], [__("Other Reserved"), 1], [__("Available"), 1]],
				d.warehouses.map((w) => `<tr class="${w.eligible ? "" : "muted"}">${td(sppEsc(w.warehouse) + (w.eligible ? "" : ` <span class="spp-tag">${sppEsc(w.reason)}</span>`))}${td(sppNum(w.actual), 1)}${td(sppNum(w.current), 1)}${td(sppNum(w.other), 1)}${td(sppNum(w.available), 1)}</tr>`),
				__("No stock in any warehouse."));
		} else if (t === "current" || t === "other") {
			const list = t === "current" ? d.current_reservations : d.other_reservations;
			html = (t === "other" ? `<p class="spp-note">${__("Stock reserved against these documents is not available for the selected requirement.")}</p>` : "") + tbl(
				[[__("Reference")], [__("Customer")], [__("Warehouse")], [__("Required"), 1], [__("Reserved"), 1], [__("Remaining"), 1], [__("Required Date")], t === "other" ? [__("Why unavailable")] : [__("Entry")]],
				list.map((s) => `<tr>${td(`<span class="spp-muted">${sppEsc(__(s.voucher_type))}</span><br>${sppLink(s.voucher_type, s.voucher_no)}`)}${td(sppEsc(s.customer || "—"))}${td(sppEsc(s.warehouse))}${td(sppNum(s.required), 1)}${td(sppNum(s.reserved), 1)}${td(sppNum(s.remaining), 1)}${td(sppDate(s.required_date))}${td(t === "other" ? sppEsc(s.reason || "") + `<br>${sppLink("Stock Reservation Entry", s.name)}` : sppLink("Stock Reservation Entry", s.name))}</tr>`),
				t === "current" ? __("No active reservations for the requirement in scope.") : __("No stock is reserved for other documents."));
		} else if (t === "req") {
			html = tbl(
				[[__("Source")], [__("Type")], [__("For Item")], [__("Required"), 1], [__("Completed"), 1], [__("Remaining"), 1], [__("Required Date")]],
				d.requirements.map((l) => `<tr>${td(`<span class="spp-muted">${sppEsc(__(l.source_type))}</span><br>${sppLink(l.source_type, l.source)}${l.customer ? `<div class="spp-muted small">${sppEsc(l.customer)}</div>` : ""}`)}${td(sppEsc(__(l.kind)) + (l.note ? `<div class="spp-muted small">${sppEsc(l.note)}</div>` : ""))}${td(sppEsc(l.parent_item || "—"))}${td(sppNum(l.required_total), 1)}${td(sppNum(l.completed), 1)}${td(sppNum(l.remaining), 1)}${td(sppDate(l.required_date))}</tr>`),
				__("No outstanding requirement in scope."))
				+ (d.production.length ? `<h6 class="spp-h6">${__("Open production of this item")}</h6>` + tbl([[__("Document")], [__("Pending Qty"), 1], [__("Expected")], [__("Status")]],
					d.production.map((p) => `<tr class="${p.applicable ? "" : "muted"}">${td(sppLink(p.doctype, p.name))}${td(sppNum(p.qty), 1)}${td(sppDate(p.date))}${td(sppEsc(p.status || ""))}</tr>`), "") : "")
				+ `<h6 class="spp-h6">${__("Allocation (by required date, then Work Order → Production Plan → Sales Order, then document no.)")}</h6>` + tbl(
				[["#"], [__("Requirement")], [__("Required"), 1], [__("Own Reserved"), 1], [__("Free Stock"), 1], [__("PO On Time"), 1], [__("PO Late"), 1], [__("Short"), 1]],
				d.allocation.map((a) => `<tr>${td(a.priority)}${td(`${sppLink(a.source_type, a.source)}<div class="spp-muted small">${sppDate(a.required_date)}${a.po_refs.length ? " · " + a.po_refs.map((p) => `${sppEsc(p.name)} (${sppNum(p.qty)}${p.late ? ", " + __("late") : ""})`).join(", ") : ""}</div>`)}${td(sppNum(a.qty), 1)}${td(sppNum(a.own), 1)}${td(sppNum(a.free), 1)}${td(sppNum(a.po_on_time), 1)}${td(sppNum(a.po_late), 1, Number(a.po_late) ? "t-red" : "")}${td(sppNum(a.short), 1, Number(a.short) ? "t-red" : "")}</tr>`),
				__("Nothing to allocate."))
				+ `<p class="spp-note">${__("“PO On Time” covers the requirement by its required date; “PO Late” is eventual coverage only — the stock will not be available on the required date.")}</p>`;
		} else if (t === "mr") {
			html = tbl(
				[[__("Material Request")], [__("Requested On")], [__("Required By")], [__("Requested"), 1], [__("Ordered"), 1], [__("Pending"), 1], [__("Linked Requirement")], [__("Status")]],
				d.material_requests.map((m) => `<tr class="${m.applicable ? "" : "muted"}">${td(sppLink("Material Request", m.name))}${td(sppDate(m.transaction_date))}${td(sppDate(m.schedule_date))}${td(sppNum(m.requested), 1)}${td(sppNum(m.ordered), 1)}${td(sppNum(m.pending), 1)}${td(sppEsc(m.linked || "—") + `<div class="spp-muted small">${sppEsc(m.reason)}</div>`)}${td(sppEsc(__(m.status)))}</tr>`),
				__("No pending Purchase-type Material Requests."))
				+ (Number(d.row.excess_mr) > 0 ? `<p class="spp-note t-purple">${__("Excess MR: {0} {1} requested beyond the actual purchase requirement.", [sppNum(d.row.excess_mr), sppEsc(d.row.stock_uom)])}</p>` : "");
		} else if (t === "po") {
			html = tbl(
				[[__("Purchase Order")], [__("Supplier")], [__("Ordered"), 1], [__("Received"), 1], [__("Pending"), 1], [__("Expected")], [__("Linked Requirement")], [__("Status")]],
				d.purchase_orders.map((p) => `<tr class="${p.applicable ? "" : "muted"}">${td(sppLink("Purchase Order", p.name) + (p.material_request ? `<div class="spp-muted small">${__("from")} ${sppLink("Material Request", p.material_request)}</div>` : ""))}${td(sppEsc(p.supplier))}${td(sppNum(p.ordered), 1)}${td(sppNum(p.received), 1)}${td(sppNum(p.pending), 1)}${td(sppDate(p.expected) + (p.late ? ` <span class="spp-st s-red"><i></i>${__("Delay")}</span>` : ""))}${td(sppEsc(p.linked || "—") + `<div class="spp-muted small">${sppEsc(p.reason)}</div>`)}${td(sppEsc(__(p.status)))}</tr>`),
				__("No outstanding Purchase Orders."))
				+ `<p class="spp-note">${__("Quantities are in Stock UOM (PO qty × conversion factor). Received quantity already sits in stock and is not counted again.")}</p>`;
		} else if (t === "calc") {
			const b = d.breakdown;
			html = `<div class="spp-calc">${b.steps.map((s) => `<div class="spp-step ${s.total ? "total" : ""}"><div><div>${s.sign ? `<b class="spp-muted">${s.sign}</b> ` : ""}${sppEsc(s.label)}</div><div class="spp-muted small">${sppEsc(s.formula)}</div></div><div class="num">${sppNum(s.value)} <span class="spp-muted small">${sppEsc(b.uom)}</span></div></div>`).join("")}</div>
				<p class="spp-note">${__("Material Requests are not treated as confirmed incoming stock: they only reduce the New MR quantity.")}${d.mode === "order" ? " " + __("Surplus is measured against the selected documents, not company-wide excess.") : ""}</p>`;
		}
		this.$root.find(".spp-dbody").html(html);
	}

	alloc_bar(r) {
		const cur = Math.max(0, Number(r.reserved_current));
		const oth = Math.max(0, Number(r.reserved_other));
		const av = Math.max(0, Number(r.available));
		const tot = cur + oth + av;
		const seg = (v, cls, l) => {
			const pct = tot ? (v / tot) * 100 : 0;
			return { html: pct ? `<i class="${cls}" style="width:${pct}%"></i>` : "", legend: `<span><b class="${cls}"></b>${l} <strong>${sppNum(v)}</strong> <em>${pct.toFixed(1)}%</em></span>` };
		};
		const parts = [seg(cur, "b-blue", __("Reserved · current order")), seg(oth, "b-amber", __("Reserved · other orders")), seg(av, "b-green", __("Available"))];
		return `<div class="spp-alloc"><div class="spp-abar">${parts.map((p) => p.html).join("") || '<i class="b-empty" style="width:100%"></i>'}</div><div class="spp-alegend">${parts.map((p) => p.legend).join("")}</div>
			${Number(r.total_stock) < 0 || Number(r.available) < 0 ? `<div class="spp-note t-red">${__("Reservations exceed physical stock — check the warnings above.")}</div>` : ""}</div>`;
	}
}
