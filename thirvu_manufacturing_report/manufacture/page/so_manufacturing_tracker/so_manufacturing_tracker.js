// Sales Order Manufacturing Tracker — read-only view over live Sales Order, flowcon and ERPNext data.
const SOMT_API = "thirvu_manufacturing_report.manufacture.page.so_manufacturing_tracker.so_manufacturing_tracker";

frappe.pages["so-manufacturing-tracker"].on_page_load = function (wrapper) {
	frappe.ui.make_app_page({ parent: wrapper, title: __("Sales Order Manufacturing Tracker"), single_column: true });
	wrapper.somt = new SOMTracker(wrapper);
};
frappe.pages["so-manufacturing-tracker"].on_page_show = function (wrapper) {
	if (wrapper.somt && wrapper.somt.loaded) wrapper.somt.refresh(true);
};

const ICON = {
	logo: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 8v8M11 8v8M15 8v8M19 8v8" opacity=".9"/></svg>',
	refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/></svg>',
	down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 4v12M6 11l6 6 6-6M5 20h14"/></svg>',
	cols: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16M15 4v16"/></svg>',
	sliders: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg>',
	factory: '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 21V10l5 3V10l5 3V10l5 3V4h3v17z"/><path d="M7 17h2M12 17h2M17 17h2"/></svg>',
	filter: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 5h16l-6 8v5l-4 2v-7z"/></svg>',
};

const KPIS = [
	{ key: "active", label: "Order items", color: "blue", test: () => true },
	{ key: "planning", label: "Planning pending", color: "purple", test: (r) => PLANNING_STATUSES.includes(r.status) },
	{ key: "shortage", label: "Material shortage", color: "red", test: (r) => r.has_plan && r.ready_lines < r.total_lines },
	{ key: "procurement", label: "Awaiting procurement", color: "orange", test: (r) => ["Requested", "Awaiting supplier", "Overdue", "Transfer pending"].some((k) => r.proc_counts[k]) },
	{ key: "ready", label: "Ready to produce", color: "green", test: (r) => r.status === "Ready to Produce" },
	{ key: "risk", label: "Delivery at risk", color: "red", test: (r) => ["At risk", "Expected delay", "Overdue"].includes(r.risk) },
	{ key: "overdue", label: "Overdue orders", color: "red", test: (r) => r.risk === "Overdue" },
];

const COLUMNS = [
	{ key: "so", label: "Sales order / Customer", sort: "sales_order", fixed: true, group: "order" },
	{ key: "item", label: "Finished goods", sort: "item_name", fixed: true, group: "order" },
	{ key: "qty", label: "Order / Pending", sort: "pending_production", group: "order" },
	{ key: "plan", label: "Planning / WO", sort: "planned_qty", group: "production" },
	{ key: "material", label: "Material readiness", sort: "readiness", group: "materials" },
	{ key: "procurement", label: "Procurement", sort: "procurement", group: "materials" },
	{ key: "current", label: "Current operation", sort: "current_stage", group: "production" },
	{ key: "production", label: "Production", sort: "production_pct", group: "production" },
	{ key: "forecast", label: "Delivery forecast", sort: "expected_delivery", group: "delivery" },
	{ key: "status", label: "Status", sort: "status", hide: true, group: "order" },
	{ key: "stages", label: "Stages · Done / Total", hide: true, group: "production" },
	{ key: "bom", label: "BOM", sort: "bom", hide: true, group: "production" },
	{ key: "wo", label: "Work order", hide: true, group: "production" },
	{ key: "committed", label: "Committed", sort: "committed", hide: true, group: "delivery" },
	{ key: "prod_end", label: "Production done", sort: "prod_end", hide: true, group: "delivery" },
	{ key: "variance", label: "Variance", sort: "variance", hide: true, group: "delivery" },
	{ key: "risk", label: "Delivery risk", sort: "risk", hide: true, group: "delivery" },
];
const GROUPS = {
	order: __("Order"),
	production: __("Production"),
	materials: __("Materials & purchasing"),
	delivery: __("Delivery"),
	raw: __("Raw material"),
};
const KPI_ICON = (d) => `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
const KPI_ICONS = {
	active: KPI_ICON('<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1"/><circle cx="4.5" cy="12" r="1"/><circle cx="4.5" cy="18" r="1"/>'),
	planning: KPI_ICON('<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>'),
	shortage: KPI_ICON('<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"/>'),
	procurement: KPI_ICON('<path d="M3 6h11v10H3zM14 9h4l3 3v4h-7"/><circle cx="7" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/>'),
	ready: KPI_ICON('<path d="M5 12.5l4.5 4.5L19 7"/>'),
	risk: KPI_ICON('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
	overdue: KPI_ICON('<path d="M12 3L2 20h20z"/><path d="M12 10v4M12 17h.01"/>'),
};
const KPI_SUB = { active: (n, rows) => `${rows.filter((r) => r.status !== "Delivered").length} ${__("active items")}`, risk: () => __("Forecast exceptions") };
const KPI_GROUPS = [
	[__("Orders"), ["active"]],
	[__("Planning"), ["planning"]],
	[__("Materials"), ["shortage", "procurement"]],
	[__("Production"), ["ready"]],
	[__("Delivery"), ["risk", "overdue"]],
];

const STATUS_COLOR = {
	"BOM Missing": "red", "Planning Pending": "purple", "Partially Planned": "purple", "Work Order Pending": "purple",
	"Material Shortage": "red", "Material Request Pending": "red", "Purchase Pending": "orange", "Waiting for Materials": "orange",
	"Ready to Produce": "blue", "In Production": "blue", "Ready for Dispatch": "green", "Partially Delivered": "green",
	Delivered: "green", "On Hold": "", Stopped: "red",
};
const PLANNING_STATUSES = ["BOM Missing", "Planning Pending", "Partially Planned", "Work Order Pending"];
const OP_COLOR = { Completed: "green", Running: "blue", Paused: "orange", Delayed: "red", "In Progress": "orange", "Work In Progress": "orange", Planned: "purple", Pending: "", "Not Started": "" };
const ACT_COLOR = { Running: "green", Idle: "", Paused: "orange", Setup: "blue", Maintenance: "orange", Breakdown: "red", Offline: "", Unknown: "" };
const SEV_COLOR = { High: "red", Medium: "orange", Low: "blue" };
const PAGE_SIZE = 50;
const RISK_COLOR = {
	"Ahead of schedule": "green", "On track": "green", "At risk": "orange", "Expected delay": "red", Overdue: "red",
	"Forecast unavailable": "", "No commitment date": "", Delivered: "green",
};
const PROC_COLOR = {
	"No shortage": "green", "Not requested": "red", "Requested — no PO": "orange", "Awaiting supplier": "orange",
	"Overdue procurement": "red", "Transfer pending": "blue", "Covered by free stock": "purple", "No material plan": "purple", "No materials listed": "",
};
const LINE_COLOR = { Ready: "green", "Not requested": "red", Requested: "orange", "Awaiting supplier": "orange", Overdue: "red", "Transfer pending": "blue", "From free stock": "purple" };
const MAT_STATE = { Ready: "green", "Short — incoming": "orange", "Short — not on order": "red", "No plan": "purple" };

const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
const fnum = (v) => (v == null ? "—" : (Math.round(v * 100) / 100).toLocaleString());
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function fdate(d, withYear) {
	if (!d) return "—";
	const p = String(d).slice(0, 10).split("-");
	return `${+p[2]} ${MONTHS[+p[1] - 1]}${withYear ? " " + p[0] : ""}`;
}
const pill = (text, color, title) => `<span class="pill ${color || ""}" ${title ? `title="${esc(title)}"` : ""}>${esc(text)}</span>`;
const bar = (pct, color) => `<div class="bar ${color || ""}"><i style="width:${Math.max(0, Math.min(100, pct || 0))}%"></i></div>`;
const docChip = (dt, name, label) => (name ? `<span class="somt-doc" data-doc="${esc(dt)}" data-name="${esc(name)}"><b>${esc(label || dt)}</b>${esc(name)}</span>` : "");
const est = (t) => `<span class="est">${esc(t || __("estimate"))}</span>`;

class SOMTracker {
	constructor(wrapper) {
		this.wrapper = wrapper;
		this.$root = $('<div class="somt"></div>').appendTo($(wrapper).find(".layout-main-section"));
		this.state = {
			filters: {}, kpi: null, sort: { key: "priority_rank", dir: 1 }, open: new Set(), tabs: {}, sub: {}, shortOnly: {}, bom: {}, group: "line", page: 0, collapsed: new Set(), view: "orders", floorFilters: {}, live: true,
			hidden: new Set(JSON.parse(localStorage.getItem("somt_hidden_cols_v4") || "null") || COLUMNS.filter((c) => c.hide).map((c) => c.key)),
		};
		this.settings = JSON.parse(localStorage.getItem("somt_settings") || "{}");
		this.render_shell();
		this.refresh();
	}

	// ---------------------------------------------------------------- data
	refresh(silent) {
		if (!silent) this.$body.html(`<div class="somt-loading">${__("Loading live order data…")}</div>`);
		return frappe
			.call({ method: `${SOMT_API}.get_tracker_data`, args: { settings: this.settings } })
			.then((r) => {
				this.data = r.message;
				this.settings = Object.assign({}, this.data.settings, { parallel_jobs: this.settings.parallel_jobs || this.data.settings.parallel_jobs });
				this.loaded = true;
				this.fill_filter_options();
				this.$root.find(".somt-pdate").text(`${__("Planning date")}: ${fdate(this.data.today, true)}`);
				this.$root.find(".prio").val(this.settings.priority || "order_date");
				this.last_orders = new Date();
				this.render();
				this.render_live();
				if (!this.floor) this.load_floor(true, true);
			})
			.catch(() => {
				this.$body.html(`<div class="somt-empty">${__("Could not load data. Check your permissions or try Refresh.")}</div>`);
			});
	}

	// ---------------------------------------------------------------- shell
	render_shell() {
		const sel = (f, label, opts) => `<div class="somt-dd" data-key="${f}" data-ph="${esc(label)}" data-opts="${esc(JSON.stringify(opts || []))}"></div>`;
		this.$root.html(`
			<div class="somt-head">
				<div class="somt-htxt">
					<div class="somt-eyebrow">${__("Production & supply chain")}</div>
					<div class="somt-title">${__("Manufacturing Control Centre")}</div>
					<div class="somt-sub">${__("Order visibility, material commitments, production execution & delivery forecasts.")}</div>
				</div>
				<div class="spacer"></div>
				<button class="somt-btn lg" data-act="assume">${ICON.sliders} ${__("Assumptions")}</button>
				<button class="somt-btn lg" data-act="refresh">${ICON.refresh} ${__("Refresh")}</button>
				<button class="somt-btn lg" data-act="xls">${ICON.down} ${__("Excel")}</button>
				<button class="somt-btn lg primary" data-act="csv">${ICON.down} ${__("Export CSV")}</button>
			</div>
			<div class="somt-tabbar">
				<div class="somt-views"><span data-view="orders" class="on">${__("Sales Order tracker")}</span><span data-view="floor"><i class="live-dot"></i>${__("Shop-floor / Real-time")}<b class="vbadge"></b></span></div>
				<div class="spacer"></div>
				<span class="somt-live"></span>
				<span class="somt-pdate somt-small"></span>
			</div>
			<div class="somt-orders">
			<div class="somt-fcard">
			<div class="somt-filters">
				<div class="somt-search"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg><input class="search" data-f="search" placeholder="${__("Search order, customer, item…")}"></div>
				<div class="somt-rawctl" title="${__("Show only orders that need this raw material")}"></div>
				${sel("sales_order", __("All sales orders"))}
				${sel("status", __("All statuses"), Object.keys(STATUS_COLOR))}
				${sel("risk", __("All delivery risks"), Object.keys(RISK_COLOR))}
				<button class="somt-btn" data-act="more">${ICON.filter} ${__("More filters")}</button>
				<a class="somt-reset" data-act="reset">${__("Reset")}</a>
				<span class="label">${__("Priority")}:</span>
				<select class="prio" title="${__("Order in which earlier orders get free stock, incoming stock and production capacity")}">
					<option value="order_date">${__("Oldest order first")}</option>
					<option value="delivery_date">${__("Earliest committed date first")}</option>
				</select>
			</div>
			<div class="somt-more">
				<label>${__("Customer")}${sel("customer", __("All"))}</label>
				<label>${__("Item")}<input data-f="item" placeholder="${__("Item code or name")}"></label>
				<label>${__("Material availability")}${sel("material", __("All"), Object.keys(MAT_STATE))}</label>
				<label>${__("Procurement")}${sel("procurement", __("All"), Object.keys(PROC_COLOR))}</label>
				<label>${__("Warehouse")}${sel("warehouse", __("All"))}</label>
				<label>${__("Item group")}${sel("item_group", __("All"))}</label>
				<label>${__("BOM")}${sel("bom", __("All"))}</label>
				<label>${__("Production plan")}${sel("production_plan", __("All"))}</label>
				<label>${__("Work order")}${sel("work_order", __("All"))}</label>
				<label>${__("Supplier")}${sel("supplier", __("All"))}</label>
				<label>${__("Operation")}${sel("operation", __("All"))}</label>
				<label>${__("Workstation")}${sel("workstation", __("All"))}</label>
				<label>${__("Priority")}${sel("priority", __("All"), ["Top 5 in queue", "Top 10 in queue"])}</label>
				<label>${__("Committed from")}<input type="date" data-f="c_from"></label>
				<label>${__("Committed to")}<input type="date" data-f="c_to"></label>
				<label>${__("Expected from")}<input type="date" data-f="e_from"></label>
				<label>${__("Expected to")}<input type="date" data-f="e_to"></label>
			</div>
			</div>
			<div class="somt-kpis"></div>
			<div class="somt-raw-sum"></div>
			
			<div class="somt-card" style="position:relative">
				<div class="somt-card-head">
					<div><h4>${__("Sales Order manufacturing tracker")}</h4>
					<div class="somt-small"><span class="cnt"></span></div></div>
					<div class="spacer"></div>
					<select class="somt-group"><option value="line">${__("Order item view")}</option><option value="so">${__("Sales order view")}</option><option value="item">${__("Item view (total demand)")}</option><option value="wo">${__("Work order view")}</option></select>
					<button class="somt-btn sm" data-act="cols">${__("Columns")}</button>
					<button class="somt-btn sm" data-act="print">${__("Print")}</button>
					<div class="somt-colmenu">${COLUMNS.filter((c) => !c.fixed).map((c) => `<label><input type="checkbox" data-col="${c.key}"> ${c.label}</label>`).join("")}</div>
				</div>
				<div class="somt-scroll"><div class="somt-body"></div></div>
				<div class="somt-pager"></div>
			</div>
			<div class="somt-modal-bg somt-inline"><div class="somt-modal" role="region"><div class="mh"></div><div class="mb"></div></div></div>
			</div>
			<div class="somt-floor" style="display:none"></div>
			<div class="somt-drawer-bg"></div>
			<div class="somt-drawer"><div class="dh"><div><div class="t"></div><div class="somt-small st"></div></div><span class="x">×</span></div><div class="db"></div></div>
		`);
		this.$body = this.$root.find(".somt-body");
		this.$drawer = this.$root.find(".somt-drawer");
		this.make_raw_control();
		this.dd = {};
		this.$root.find(".somt-orders .somt-dd").each((_, el) => {
			const $el = $(el);
			this.dd[$el.data("key")] = this.make_dd($el, "data-f", $el.data("key"), $el.data("ph"), $el.data("opts") || []);
		});
		this.bind();
	}

	bind() {
		const me = this;
		const $r = this.$root;
		$r.on("click", "[data-act]", function () {
			const act = $(this).data("act");
			if (act === "refresh") me.refresh();
			if (act === "csv") me.export("csv");
			if (act === "xls") me.export("xls");
			if (act === "assume") me.show_assumptions();
			if (act === "more") $r.find(".somt-more").toggleClass("open");
			if (act === "reset") me.reset_filters();
			if (act === "cols") $r.find(".somt-colmenu").toggleClass("open");
			if (act === "modal-close") me.close_modal();
			if (act === "live-toggle") me.toggle_live();
			if (act === "print") window.print();
			if (act === "floor-refresh") me.load_floor();
			if (act === "page-prev") { me.state.page = Math.max(me.state.page - 1, 0); me.render_table(); }
			if (act === "page-next") { me.state.page += 1; me.render_table(); }
			if (act === "alerts-more") { me.state.alerts_shown = (Math.max(me.state.alerts_shown || 4, 4)) + 4; me.render_floor(); }
			if (act === "floor-reset") { me.state.floorFilters = {}; me.state.alerts_shown = 4; me.render_floor(); }
			if (act === "alerts-less") { me.state.alerts_shown = 4; me.render_floor(); }
			if (act === "modal-prev") me.step_modal(-1);
			if (act === "modal-next") me.step_modal(1);
		});
		const exact_ok = (el) => {
			const v = $(el).val(), vals = $(el).data("values");
			return !$(el).data("exact") || !v || !vals || vals.has(v);
		};
		$r.on("input change", "[data-f]", frappe.utils.debounce(function () {
			if (!exact_ok(this)) return;
			if ((me.state.filters[$(this).data("f")] || "") === ($(this).val() || "")) return;
			me.state.filters[$(this).data("f")] = $(this).val();
			me.render();
		}, 200));
		$r.on("change", ".somt-group", function () {
			me.state.group = $(this).val();
			me.state.page = 0;
			me.render_table();
		});
		$r.on("click", "tr.grp-hdr", function () {
			const k = String($(this).data("g"));
			me.state.collapsed.has(k) ? me.state.collapsed.delete(k) : me.state.collapsed.add(k);
			me.render_table();
		});
		$r.on("click", ".somt-views span", function () {
			me.switch_view($(this).data("view"));
		});
		$r.on("change input", "[data-ff]", frappe.utils.debounce(function () {
			if (!exact_ok(this)) return;
			if ($(this).is(":checkbox")) $(this).val(this.checked ? "1" : "");
			if ((me.state.floorFilters[$(this).data("ff")] || "") === ($(this).val() || "")) return;
			me.state.floorFilters[$(this).data("ff")] = $(this).val();
			me.render_floor();
		}, 150));
		$r.on("click", "[data-ws-open]", function (e) {
			e.stopPropagation();
			me.show_workstation($(this).data("ws-open"));
		});
		$r.on("click", ".somt-ws2", function (e) {
			if ($(e.target).closest(".somt-doc").length) return;
			me.show_workstation($(this).data("ws"));
		});
		$r.on("click", "[data-alert]", function (e) {
			e.stopPropagation();
			const [action, key] = String($(this).data("alert")).split("|");
			me.alert_action(key, action);
		});
		$r.on("click", "[data-jc-op]", function (e) {
			e.stopPropagation();
			const [id, row] = String($(this).data("jc-op")).split("|");
			const r = me.row(id);
			me.show_operation(r, r.operations.findIndex((o) => o.row_id === row));
		});
		$r.on("change", ".prio", function () {
			me.settings.priority = $(this).val();
			localStorage.setItem("somt_settings", JSON.stringify(me.settings));
			me.refresh();
		});
		$r.on("click", ".somt-kpi, .somt-kpi2", function () {
			const k = $(this).data("k");
			me.state.kpi = me.state.kpi === k ? null : k;
			me.render();
		});
		$r.on("change", ".somt-colmenu input", function () {
			const c = $(this).data("col");
			$(this).is(":checked") ? me.state.hidden.delete(c) : me.state.hidden.add(c);
			localStorage.setItem("somt_hidden_cols_v4", JSON.stringify([...me.state.hidden]));
			me.render_table();
		});
		$(document).on("click.somt", (e) => {
			if (!$(e.target).closest(".somt-colmenu, [data-act=cols]").length) $r.find(".somt-colmenu").removeClass("open");
		});
		$r.on("click", "th.sortable", function () {
			const k = $(this).data("sort");
			me.state.sort = { key: k, dir: me.state.sort.key === k ? -me.state.sort.dir : 1 };
			me.render_table();
		});
		$r.on("click", "tr.main", function (e) {
			if ($(e.target).closest(".somt-doc, a, .somt-chip").length) return;
			me.open_modal($(this).data("id"));
		});
		$r.on("click", ".somt-chip", function (e) {
			e.stopPropagation();
			me.show_stage($(this).data("id"), +$(this).data("i"));
		});
		$r.on("click", ".somt-tab", function () {
			me.state.tabs[$(this).data("id")] = $(this).data("tab");
			me.render_modal();
		});
		$r.on("click", ".seg span", function () {
			me.state.shortOnly[$(this).data("id")] = $(this).data("v") === 1;
			me.render_modal();
		});
		$r.on("click", "[data-doc]", function (e) {
			e.stopPropagation();
			if (me.state.view === "floor" && $(this).data("doc") === "Sales Order") {
				return me.goto_order(String($(this).data("name")), $(this).data("wo") || "");
			}
			me.open_doc($(this).data("doc"), $(this).data("name"));
		});
		$r.on("click", "[data-drill]", function (e) {
			e.stopPropagation();
			const [kind, id, idx] = String($(this).data("drill")).split("|");
			const row = me.row(id);
			const m = row.materials[+idx];
			if (kind === "others") me.show_reserved_others(row, m);
			if (kind === "earlier") me.show_earlier(row, m);
			if (kind === "stock") me.show_stock(row, m);
			if (kind === "incoming") me.show_incoming(row, m);
		});
		$r.on("click", "[data-tl]", function () {
			const [id, idx] = String($(this).data("tl")).split("|");
			me.show_timeline_stage(me.row(id), +idx);
		});
		$r.on("click", "[data-op]", function (e) {
			e.stopPropagation();
			const [id, idx] = String($(this).data("op")).split("|");
			me.show_operation(me.row(id), +idx);
		});
		$r.on("click", "[data-raw-pick]", function () {
			const code = $(this).data("raw-pick");
			me.state.filters.raw = code;
			me.$root.find("[data-f=raw]").val(code);
			me.render();
		});
		$r.on("click", ".somt-subtabs span", function () {
			me.state.sub[$(this).data("id")] = $(this).data("sub");
			me.render_modal();
		});
		$r.on("click", ".somt-tree .tg", function () {
			$(this).closest(".node").toggleClass("closed");
		});
		$r.on("click", ".somt-drawer-bg, .somt-drawer .x", () => this.close_drawer());
		$r.on("click", ".somt-modal-bg", (e) => {
			if (e.target === e.currentTarget) this.close_modal();
		});
		this.setup_realtime();
		$(document).on("keydown.somt", (e) => {
			if (e.key !== "Escape") return;
			if (this.$drawer.hasClass("open")) this.close_drawer();
			else if (this.state.modal) this.close_modal();
		});
	}

	row(id) {
		return this.data.rows.find((r) => r.id === id);
	}

	fill_filter_options() {
		const opts = (key, values) => this.dd[key] && this.dd[key].set_values(values);
		const rows = this.data.rows;
		const uniq = (fn) => [...new Set(rows.flatMap(fn))].filter(Boolean).sort();
		opts("sales_order", uniq((r) => [r.sales_order]));
		opts("customer", uniq((r) => [r.customer_name]));
		opts("warehouse", uniq((r) => r.warehouses));
		opts("item_group", uniq((r) => [r.item_group]));
		opts("bom", uniq((r) => r.boms.map((b) => b.bom)));
		opts("production_plan", uniq((r) => r.production_plans));
		opts("work_order", uniq((r) => [...r.work_orders.map((w) => w.name), ...r.pwos.map((p) => p.name)]));
		opts("supplier", uniq((r) => r.suppliers));
		opts("operation", uniq((r) => r.op_names));
		opts("workstation", uniq((r) => r.workstations));
		const mats = {};
		rows.forEach((r) => r.materials.forEach((m) => (mats[m.item_code] = m.item_name || "")));
		this.material_codes = new Set(Object.keys(mats).map((c) => c.toLowerCase()));
		if (this.rawctl) this.rawctl.set_data(Object.keys(mats).sort().map((c) => ({ value: c, label: c, description: mats[c] })));
	}

	// Filter dropdown: core Frappe Autocomplete, same look as Link fields.
	// The filter applies only when the text is empty or one of the listed values.
	make_dd($parent, attr, key, placeholder, values, current) {
		const ctl = frappe.ui.form.make_control({
			parent: $parent,
			df: { fieldtype: "Autocomplete", fieldname: key, placeholder, max_items: 200, options: [] },
			render_input: true,
			only_input: true,
		});
		const $in = ctl.$input.attr(attr, key).attr("data-exact", 1).attr("autocomplete", "off").addClass("somt-dd-input");
		ctl.set_values = (vals) => {
			const list = (vals || []).map((v) => (typeof v === "object" ? v : { value: String(v), label: __(String(v)) }));
			ctl.set_data(list);
			$in.data("values", new Set(list.map((v) => v.value)));
		};
		ctl.set_values(values);
		if (current) $in.val(current);
		this.show_all_on_focus(ctl);
		$in.on("awesomplete-selectcomplete", () => $in.trigger("change"));
		return ctl;
	}

	// Clicking a filter that already has a value lists every option again;
	// typing narrows the list as usual.
	show_all_on_focus(ctl) {
		const aw = ctl.awesomplete;
		if (!aw) return;
		const filter = aw.filter;
		aw.filter = function (item, input) {
			return ctl._show_all ? true : filter.call(this, item, input);
		};
		ctl.$input.on("focus", () => setTimeout(() => ctl.$input.select(), 0));
		ctl.$input.on("focus click", () => {
			ctl._show_all = true;
			aw.list = ctl.get_data();
			aw.evaluate();
			aw.open();
		});
		ctl.$input.on("keydown", (e) => {
			if (!["ArrowUp", "ArrowDown", "Enter", "Escape", "Tab"].includes(e.key)) ctl._show_all = false;
		});
	}

	// Raw material filter: core Frappe Autocomplete (same dropdown as Link fields)
	make_raw_control() {
		this.rawctl = frappe.ui.form.make_control({
			parent: this.$root.find(".somt-rawctl"),
			df: { fieldtype: "Autocomplete", fieldname: "raw", placeholder: __("Raw material…"), max_items: 50, options: [] },
			render_input: true,
			only_input: true,
		});
		this.rawctl.$input.attr("data-f", "raw").addClass("rawmat").attr("autocomplete", "off");
		this.show_all_on_focus(this.rawctl);
		this.rawctl.$input.on("awesomplete-selectcomplete", () => this.rawctl.$input.trigger("change"));
	}

	// raw-material filter: exact code when it matches one, otherwise any code / name containing the text
	raw_query() {
		const q = (this.state.filters.raw || "").trim().toLowerCase();
		if (!q) return null;
		return { q, exact: !!(this.material_codes && this.material_codes.has(q)) };
	}

	raw_hit(m) {
		const rq = this.raw_query();
		if (!rq) return false;
		if (rq.exact) return m.item_code.toLowerCase() === rq.q;
		return m.item_code.toLowerCase().includes(rq.q) || (m.item_name || "").toLowerCase().includes(rq.q);
	}

	raw_matches(r) {
		return r.materials.filter((m) => this.raw_hit(m));
	}

	reset_filters() {
		this.state.filters = {};
		this.state.kpi = null;
		this.$root.find("[data-f]").val("");
		this.render();
	}

	// ---------------------------------------------------------------- filtering
	filtered() {
		const f = this.state.filters;
		const q = (f.search || "").toLowerCase().trim();
		const kpi = KPIS.find((k) => k.key === this.state.kpi);
		const rows = this.data.rows.filter((r) => {
			if (kpi && !kpi.test(r)) return false;
			if (f.sales_order && r.sales_order !== f.sales_order) return false;
			if (f.status && r.status !== f.status) return false;
			if (f.risk && r.risk !== f.risk) return false;
			if (f.customer && r.customer_name !== f.customer) return false;
			if (f.procurement && r.procurement !== f.procurement) return false;
			if (f.material && r.material_state !== f.material) return false;
			if (f.warehouse && !r.warehouses.includes(f.warehouse)) return false;
			if (f.item_group && r.item_group !== f.item_group) return false;
			if (f.bom && !r.boms.some((b) => b.bom === f.bom)) return false;
			if (f.production_plan && !r.production_plans.includes(f.production_plan)) return false;
			if (f.work_order && !r.work_orders.some((w) => w.name === f.work_order) && !r.pwos.some((p) => p.name === f.work_order)) return false;
			if (f.supplier && !r.suppliers.includes(f.supplier)) return false;
			if (f.operation && !r.op_names.includes(f.operation)) return false;
			if (f.workstation && !r.workstations.includes(f.workstation)) return false;
			if (f.priority === "Top 5 in queue" && !(r.queue_position && r.queue_position <= 5)) return false;
			if (f.priority === "Top 10 in queue" && !(r.queue_position && r.queue_position <= 10)) return false;
			if (f.item && !`${r.item_code} ${r.item_name}`.toLowerCase().includes(f.item.toLowerCase())) return false;
			if (f.raw && f.raw.trim() && !this.raw_matches(r).length) return false;
			if (f.c_from && (!r.committed || r.committed < f.c_from)) return false;
			if (f.c_to && (!r.committed || r.committed > f.c_to)) return false;
			if (f.e_from && (!r.expected_delivery || r.expected_delivery < f.e_from)) return false;
			if (f.e_to && (!r.expected_delivery || r.expected_delivery > f.e_to)) return false;
			if (q) {
				const hay = [r.sales_order, r.customer_name, r.item_code, r.item_name, r.bom, ...r.mwos.map((m) => m.name), ...r.pwos.map((p) => p.name), ...r.plans.map((p) => p.name), ...r.work_orders.map((w) => w.name), ...r.production_plans].join(" ").toLowerCase();
				if (!hay.includes(q)) return false;
			}
			return true;
		});
		const { key, dir } = this.state.sort;
		rows.sort((a, b) => {
			const x = a[key], y = b[key];
			if (x == null && y == null) return 0;
			if (x == null) return 1;
			if (y == null) return -1;
			return (typeof x === "number" ? x - y : String(x).localeCompare(String(y))) * dir || a.idx - b.idx;
		});
		return rows;
	}

	// ---------------------------------------------------------------- render
	render() {
		if (!this.data) return;
		const base = this.data.rows;
		const card = (k) => {
			const n = base.filter(k.test).length;
			return `<div class="somt-kpi2 c-${k.color} ${this.state.kpi === k.key ? "active" : ""}" data-k="${k.key}" title="${__("Click to filter")}">
				<div class="kt"><span class="l">${__(k.label)}</span><span class="ic">${KPI_ICONS[k.key] || ""}</span></div>
				<div class="v">${n}</div><div class="s">${KPI_SUB[k.key] ? KPI_SUB[k.key](n, base) : __("Click to filter")}</div></div>`;
		};
		this.$root.find(".somt-kpis").html(`<div class="somt-kpirow">${KPIS.map(card).join("")}</div>`);
		this.render_table();
		this.render_modal();
	}

	visible(col) {
		return !this.state.hidden.has(col);
	}

	render_table() {
		const rows = this.filtered();
		this.$root.find(".cnt").text(`${rows.length} ${rows.length === 1 ? __("order item") : __("order items")}`);
		this.$root.find(".somt-colmenu input").each((_, el) => (el.checked = this.visible($(el).data("col"))));
		if (!this.data.rows.length) {
			this.$body.html(`<div class="somt-empty">${__("There are no open Sales Orders on this site.")}</div>`);
			return;
		}
		if (!rows.length) {
			this.render_raw_summary(rows);
			this.$body.html(`<div class="somt-empty">${__("No order items match these filters.")} <a data-act="reset">${__("Reset filters")}</a></div>`);
			return;
		}
		const cols = COLUMNS.filter((c) => c.fixed || this.visible(c.key));
		if (this.raw_query()) {
			const at = cols.map((c) => c.group).lastIndexOf("order") + 1;
			cols.splice(at, 0, { key: "raw", label: __("Need · Usable · Short · Incoming"), group: "raw" });
		}
		this.render_raw_summary(rows);
		const { key, dir } = this.state.sort;
		const head = cols.map((c) => {
			const cls = [c.sort ? "sortable" : "", c.key === "so" ? "frz c-so" : "", c.key === "item" ? "frz2 c-item" : ""].join(" ");
			const arrow = c.sort ? `<i class="srt ${c.sort === key ? "on" : ""}">${c.sort === key ? (dir > 0 ? "↑" : "↓") : "↕"}</i>` : "";
			return `<th class="${cls}" ${c.sort ? `data-sort="${c.sort}"` : ""}>${c.label}${arrow}</th>`;
		}).join("");
		const line = (r) => `<tr class="main ${this.state.modal === r.id ? "open" : ""}" data-id="${esc(r.id)}" title="${__("Click to open details")}">${cols.map((c) => this.cell(c.key, r).replace(/^<td/, `<td data-label="${esc(c.label)}"`)).join("")}</tr>`;
		let body;
		const $pager = this.$root.find(".somt-pager");
		if (this.state.group === "line") {
			const pages = Math.max(Math.ceil(rows.length / PAGE_SIZE), 1);
			this.state.page = Math.min(this.state.page, pages - 1);
			body = rows.slice(this.state.page * PAGE_SIZE, (this.state.page + 1) * PAGE_SIZE).map(line).join("");
			$pager.html(pages > 1 ? `<button class="somt-btn sm" data-act="page-prev" ${this.state.page ? "" : "disabled"}>‹</button> <span class="somt-small">${__("Page")} ${this.state.page + 1} / ${pages}</span> <button class="somt-btn sm" data-act="page-next" ${this.state.page < pages - 1 ? "" : "disabled"}>›</button>` : "");
		} else {
			$pager.empty();
			body = this.group_rows(rows).map((g) => this.group_header(g, cols.length) + (this.state.collapsed.has(g.key) ? "" : g.rows.map(line).join(""))).join("");
		}
		const groups = [];
		cols.forEach((c) => {
			const last = groups[groups.length - 1];
			if (last && last.g === c.group) last.n += 1;
			else groups.push({ g: c.group, n: 1 });
		});
		const ghead = groups.map((x) => `<th class="grp grp-${x.g}" colspan="${x.n}">${GROUPS[x.g]}</th>`).join("");
		this.$body.html(`<table class="somt-table somt-neat"><thead><tr class="col-row">${head}</tr></thead><tbody>${body}</tbody></table>`);
	}

	group_rows(rows) {
		const by = new Map();
		const add = (key, label, r) => {
			if (!by.has(key)) by.set(key, { key, label, rows: [] });
			by.get(key).rows.push(r);
		};
		rows.forEach((r) => {
			if (this.state.group === "so") add(r.sales_order, `${r.sales_order} · ${r.customer_name}`, r);
			else if (this.state.group === "item") add(r.item_code, `${r.item_code} · ${r.item_name || ""}`, r);
			else {
				const wos = [...r.work_orders.map((w) => w.name), ...r.pwos.map((p) => p.name)];
				if (!wos.length) add("—", __("No work order yet"), r);
				wos.forEach((w) => add(w, w, r));
			}
		});
		return [...by.values()];
	}

	group_header(g, span) {
		const rows = g.rows;
		const sum = (k) => rows.reduce((a, r) => a + (r[k] || 0), 0);
		const worst = ["Overdue", "Expected delay", "At risk", "Forecast unavailable", "On track", "Ahead of schedule", "Delivered"].find((k) => rows.some((r) => r.risk === k));
		const latest = rows.map((r) => r.expected_delivery).filter(Boolean).sort().pop();
		const short = rows.reduce((a, r) => a + r.materials.filter((m) => m.shortage > 0).length, 0);
		const open = !this.state.collapsed.has(g.key);
		return `<tr class="grp-hdr" data-g="${esc(g.key)}"><td colspan="${span}">
			<span class="somt-caret" style="${open ? "transform:rotate(90deg)" : ""}">▶</span> <b>${esc(g.label)}</b>
			<span class="gh">${rows.length} ${__("lines")}</span>
			<span class="gh">${__("Demand")} <b>${fnum(sum("qty"))}</b></span>
			<span class="gh">${__("Made")} ${fnum(sum("produced"))} · ${__("Delivered")} ${fnum(sum("delivered"))} · ${__("Pending")} ${fnum(sum("pending_production"))}</span>
			<span class="gh">${short} ${__("short material lines")}</span>
			${latest ? `<span class="gh">${__("Last expected")} ${fdate(latest, true)}</span>` : ""}
			${worst ? pill(worst, RISK_COLOR[worst]) : ""}</td></tr>`;
	}

	render_raw_summary(rows) {
		const $s = this.$root.find(".somt-raw-sum");
		const rq = this.raw_query();
		if (!rq) return $s.empty();
		const hits = rows.flatMap((r) => this.raw_matches(r));
		const codes = [...new Set(hits.map((m) => m.item_code))];
		if (!codes.length) return $s.html(`<div class="somt-raw-bar">${__("No open order needs a raw material matching")} <b>${esc(this.state.filters.raw)}</b>.</div>`);
		if (codes.length > 1) {
			return $s.html(`<div class="somt-raw-bar"><b>${codes.length}</b> ${__("raw materials match")} “${esc(this.state.filters.raw)}” ${__("in")} <b>${rows.length}</b> ${__("order lines")} — ${__("pick one for totals")}: ${codes.slice(0, 8).map((c) => `<a data-raw-pick="${esc(c)}">${esc(c)}</a>`).join(", ")}${codes.length > 8 ? " …" : ""}</div>`);
		}
		const m0 = hits[0];
		const sum = (k) => hits.reduce((a, m) => a + (m[k] || 0), 0);
		const short = sum("shortage");
		return $s.html(`<div class="somt-raw-bar">
			<div class="rt"><div class="code">${esc(m0.item_code)}</div><div class="somt-small">${esc(m0.item_name || "")} · ${esc(m0.uom || "")}</div></div>
			<div class="rs"><span>${__("Needed by")}</span><b>${rows.length} ${__("order lines")}</b></div>
			<div class="rs"><span>${__("Total required")}</span><b>${fnum(sum("required"))}</b></div>
			<div class="rs"><span>${__("Actual stock")}</span><b>${fnum(m0.actual_stock)}</b></div>
			<div class="rs"><span>${__("Usable for these orders")}</span><b>${fnum(sum("usable"))}</b></div>
			<div class="rs"><span>${__("Short")}</span><b class="${short > 0 ? "var-pos" : "var-neg"}">${fnum(short)}</b></div>
			<div class="rs"><span>${__("Incoming on POs")}</span><b>${fnum(sum("incoming_qty"))}</b></div>
			<div class="rs"><span>${__("Not on any PO")}</span><b class="${sum("uncovered") > 0 ? "var-pos" : ""}">${fnum(sum("uncovered"))}</b></div>
		</div>`);
	}

	// ---------------------------------------------------------------- detail popup
	open_modal(id) {
		this.state.modal = id;
		if (this.raw_query() && !this.state.tabs[id]) {
			this.state.tabs[id] = "materials";
			this.state.sub[id] = "materials";
		}
		const was_open = this.$root.find(".somt-modal-bg").hasClass("open");
		this.$root.find(".somt-modal-bg").addClass("open");
		this.$root.find("tr.main").removeClass("open").filter((_, el) => $(el).data("id") === id).addClass("open");
		this.render_modal(true);
		const el = this.$root.find(".somt-modal-bg")[0];
		if (el && !was_open) el.scrollIntoView({ behavior: "smooth", block: "start" });
		else if (el && el.getBoundingClientRect().top > window.innerHeight * 0.6) el.scrollIntoView({ behavior: "smooth", block: "start" });
	}

	close_modal() {
		this.state.modal = null;
		this.$root.find(".somt-modal-bg").removeClass("open");
		this.$root.find("tr.main").removeClass("open");
	}

	step_modal(delta) {
		const rows = this.filtered();
		const i = rows.findIndex((r) => r.id === this.state.modal);
		const next = rows[i + delta];
		if (next) this.open_modal(next.id);
	}

	render_modal(reset_scroll) {
		const id = this.state.modal;
		if (!id || !this.data) return;
		const r = this.row(id);
		if (!r) return this.close_modal();
		const rows = this.filtered();
		const i = rows.findIndex((x) => x.id === id);
		const $mb = this.$root.find(".somt-modal .mb");
		const scroll = 0;
		this.$root.find(".somt-modal .mh").html(`
			<div class="mrow">
				<div class="mt">
					<div class="somt-eyebrow">${__("Selected order item")}</div>
					<div class="t"><a data-doc="Sales Order" data-name="${esc(r.sales_order)}">${esc(r.sales_order)}</a><span class="sep">/</span>${esc(r.item_code)}</div>
					<div class="somt-small">${esc(r.item_name || "")} · ${esc(r.customer_name)} · ${__("Line")} ${r.idx} · ${__("Priority")} #${r.priority_rank}</div>
				</div>
				<div class="mpills">${pill(r.status, STATUS_COLOR[r.status])}${pill(r.risk, RISK_COLOR[r.risk])}</div>
				<div class="mnav">
					<button class="somt-btn sm" data-act="modal-prev" ${i <= 0 ? "disabled" : ""} title="${__("Previous item")}">‹</button>
					<span class="somt-small">${i + 1} / ${rows.length}</span>
					<button class="somt-btn sm" data-act="modal-next" ${i < 0 || i >= rows.length - 1 ? "disabled" : ""} title="${__("Next item")}">›</button>
					<span class="x" data-act="modal-close" title="${__("Close details")}">×</span>
				</div>
			</div>
`);
		$mb.html(this.detail(r)).scrollTop(scroll);
		if (this.state.tabs[r.id] === "materials" && this.state.sub[r.id] === "bom") this.load_bom(r);
	}

	stage_chips(r) {
		const done = r.stages.filter((s) => s.state === "done").length;
		return `<div class="somt-stages">${r.stages.map((s, i) => `
			<div class="somt-chip ${s.state}" data-id="${esc(r.id)}" data-i="${i}" title="${esc(s.label)} — ${__("click for details")}">
				<div class="n">${esc(s.label)}</div><div class="q num"><span>${fnum(s.done)}/${fnum(s.total)}</span><i>${s.state === "done" ? "✓" : s.state === "active" ? "◐" : "○"}</i></div>
				${bar(s.pct, s.state === "done" ? "green" : "orange")}</div>`).join("")}</div>
			<div class="somt-stage-foot">${done}/${r.stages.length} ${__("stages complete")} · ${r.progress}% ${__("overall")} · ${__("current")}: <b>${esc(r.current_stage)}</b></div>`;
	}

	cell(key, r) {
		const docs = (list, dt, label) => (list.length ? list.map((n) => docChip(dt, n, label)).join("<br>") : '<span class="faint">—</span>');
		switch (key) {
			case "so":
				return `<td class="frz c-so"><div class="nso"><a data-doc="Sales Order" data-name="${esc(r.sales_order)}">${esc(r.sales_order)}</a> <span class="muted">· ${r.idx}</span></div>
					<div class="somt-small nsub" title="${esc(r.customer_name)}">${esc(r.customer_name)}</div></td>`;
			case "item":
				return `<td class="frz2 c-item"><div class="nmain" title="${esc(r.item_name)}">${esc(r.item_name || r.item_code)}</div>
					<div class="somt-small nsub">${esc(r.item_code)} · ${r.priority_rank <= 5 ? __("High priority") : __("Priority")} #${r.priority_rank}</div></td>`;
			case "stages": {
				const done = r.stages.filter((s) => s.state === "done").length;
				return `<td><div class="somt-stages">${r.stages.map((s, i) => `
					<div class="somt-chip ${s.state}" data-id="${esc(r.id)}" data-i="${i}" title="${esc(s.label)} — ${__("click for details")}">
						<div class="n">${esc(s.label)}</div><div class="q num"><span>${fnum(s.done)}/${fnum(s.total)}</span><i>${s.state === "done" ? "✓" : s.state === "active" ? "◐" : "○"}</i></div>
						${bar(s.pct, s.state === "done" ? "green" : "orange")}</div>`).join("")}</div>
					<div class="somt-stage-foot"><span>${done}/${r.stages.length} ${__("stages complete")} · ${r.progress}% ${__("overall")}</span></div></td>`;
			}
			case "qty":
				return `<td class="num"><div class="nmain">${fnum(r.qty)} <span class="muted" style="font-weight:400">/ ${fnum(r.pending_production)}</span></div><div class="somt-small">${esc(r.uom || "")} ${__("to make")}</div></td>`;
			case "bom":
				return `<td>${r.bom ? docChip("BOM", r.bom, "") : '<span class="faint">—</span>'}</td>`;
			case "plan": {
				const first = r.production_plans[0] ? ["Production Plan", r.production_plans[0]] : r.mwos[0] ? ["Marketing WorkOrder", r.mwos[0].name] : r.work_orders[0] ? ["Work Order", r.work_orders[0].name] : r.pwos[0] ? ["Production WorkOrder", r.pwos[0].name] : null;
				const nwo = r.work_orders.length + r.pwos.length;
				return `<td>${first ? `<a class="nlink" data-doc="${esc(first[0])}" data-name="${esc(first[1])}">${esc(first[1])}</a><div class="somt-small">${nwo} WO · ${fnum(r.work_order_qty || r.planned_qty)} ${esc(r.uom || "")}</div>` : `<span class="faint">${__("Not planned")}</span><div class="somt-small">${(r.draft_pwos || []).length ? __("draft WO only") : "—"}</div>`}</td>`;
			}
			case "wo":
				return `<td>${r.pwos.length || r.work_orders.length ? [...r.pwos.map((p) => docChip("Production WorkOrder", p.name, "")), ...r.work_orders.map((w) => docChip("Work Order", w.name, ""))].join("<br>") : '<span class="faint">—</span>'}</td>`;
			case "current": {
				const op = r.operations.find((o) => o.pending_qty > 0);
				if (op) return `<td><div class="nmain">${esc(op.operation)}</div><div class="somt-small">${fnum(op.completed_qty)}/${fnum(op.planned_qty)} ${esc(r.uom || "")} · ${esc(op.workstation || "—")}${op.source !== "Work Order" ? " · " + __("planned") : ""}</div></td>`;
				const st = r.stages.find((s) => s.state !== "done");
				return `<td>${st ? `<div class="nmain">${esc(st.label)}</div><div class="somt-small">${fnum(st.done)}/${fnum(st.total)}</div>` : `<div class="nmain" style="color:var(--somt-green)">${__("All done")}</div>`}</td>`;
			}
			case "material": {
				if (!r.has_plan) return `<td><span class="faint">${__("No material plan")}</span>${bar(0)}</td>`;
				const c = r.readiness >= 100 ? "green" : r.readiness > 0 ? "orange" : "";
				return `<td><div class="nmet"><b>${r.readiness}%</b> · ${r.ready_lines}/${r.total_lines}</div>${bar(r.readiness, c)}</td>`;
			}
			case "production": {
				const pct = r.production_pct || 0;
				return `<td><div class="nmet"><b>${fnum(r.produced)}/${fnum(r.qty)}</b> · ${pct}%</div>${bar(pct, pct >= 100 ? "green" : "")}</td>`;
			}
			case "forecast": {
				if (r.risk === "Delivered") return `<td><div class="nmain" style="color:var(--somt-green)">${__("Delivered")}</div><div class="somt-small">${fdate(r.expected_delivery)}</div></td>`;
				const late = r.risk === "Overdue" || (r.variance != null && r.variance > 0);
				const v = r.variance == null ? "" : ` · ${r.variance > 0 ? "+" : ""}${r.variance}d`;
				const estimate = r.confidence && r.confidence !== "High" ? ` <span title="${__("estimate")}">*</span>` : "";
				return `<td><div class="nmain" style="color:var(--somt-${r.expected_delivery ? (late ? "red" : "green") : "red"})">${r.expected_delivery ? fdate(r.expected_delivery) + estimate : __("Unknown")}</div>
					<div class="somt-small">${__("Due")} ${fdate(r.committed)}${v}</div></td>`;
			}
			case "procurement":
				return `<td>${pill(r.procurement === "No shortage" ? __("Not required") : r.procurement, PROC_COLOR[r.procurement])}</td>`;
			case "progress":
				return `<td><div class="somt-metric"><div class="top"><span>${r.progress}%</span></div>${bar(r.progress, r.progress >= 100 ? "green" : "")}
					<div class="somt-small" style="margin-top:3px">${fnum(r.produced)} / ${fnum(r.qty)} ${__("produced")}</div></div></td>`;
			case "committed":
				return `<td class="num">${fdate(r.committed, true)}</td>`;
			case "prod_end":
				return `<td class="num">${r.prod_end ? fdate(r.prod_end, true) + `<div>${est()}</div>` : '<span class="faint">—</span>'}</td>`;
			case "expected": {
				return `<td class="num">${r.expected_delivery ? `<b>${fdate(r.expected_delivery, true)}</b><div>${r.risk === "Delivered" ? est(__("actual")) : est(__("estimate") + " · " + r.confidence.toLowerCase() + " " + __("confidence"))}</div>` : `<span class="faint">${__("Unavailable")}</span>`}</td>`;
			}
			case "variance": {
				if (r.variance == null) return `<td class="faint">—</td>`;
				const cls = r.variance > 0 ? "var-pos" : r.variance < 0 ? "var-neg" : "";
				return `<td class="num"><span class="${cls}">${r.variance > 0 ? "+" : ""}${r.variance} d</span><div class="somt-small">${r.variance > 0 ? __("late") : r.variance < 0 ? __("early") : __("on date")}</div></td>`;
			}
			case "raw": {
				const ms = this.raw_matches(r);
				const one = (m) => `<div class="somt-rawcell">
					${this.raw_query().exact ? "" : `<div><b>${esc(m.item_code)}</b> <span class="somt-small">${esc(m.item_name || "")}</span></div>`}
					<div class="num">${fnum(m.required)} · ${fnum(m.usable)} · <b class="${m.shortage > 0 ? "var-pos" : "var-neg"}">${fnum(m.shortage)}</b> · ${fnum(m.incoming_qty)} <span class="somt-small">${esc(m.uom || "")}</span></div>
					<div>${pill(m.shortage > 0 ? m.proc_status : "Ready", m.shortage > 0 ? LINE_COLOR[m.proc_status] : "green")}${m.shortage > 0 ? ` <span class="somt-small">${__("by")} ${fdate(m.ready_date, true)}${m.confirmed ? "" : " " + __("(est.)")}</span>` : ""}</div></div>`;
				return `<td class="c-raw">${ms.slice(0, 2).map(one).join("")}${ms.length > 2 ? `<div class="somt-small">+${ms.length - 2} ${__("more")}</div>` : ""}</td>`;
			}
			case "status":
				return `<td>${pill(r.status, STATUS_COLOR[r.status])}</td>`;
			case "risk":
				return `<td>${pill(r.risk, RISK_COLOR[r.risk], r.action && r.action.bottleneck)}<div class="somt-small" style="margin-top:4px;max-width:170px">${esc(r.action.bottleneck)}</div></td>`;
		}
		return "<td></td>";
	}

	// ---------------------------------------------------------------- expanded detail
	detail(r) {
		const tab = this.state.tabs[r.id] || "summary";
		const shortN = r.materials.filter((m) => m.shortage > 0).length;
		const tabs = [
			["summary", __("Summary")],
			["production", __("Production"), r.ahead.length ? `${r.ahead.length} ${__("ahead")}` : null],
			["materials", __("Materials & purchasing"), r.total_lines ? `${shortN} ${__("short")}` : null],
			["delivery", __("Delivery")],
		];
		const body = {
			summary: () => this.tab_summary(r),
			production: () => this.tab_production(r),
			materials: () => this.tab_materials_section(r),
			delivery: () => this.tab_delivery(r),
		}[tab]();
		return `<div class="somt-detail"><div class="somt-tabs">${tabs.map(([k, l, c]) => `<div class="somt-tab ${tab === k ? "active" : ""}" data-id="${esc(r.id)}" data-tab="${k}">${l}${c ? `<span class="cnt">${c}</span>` : ""}</div>`).join("")}</div>${body}</div>`;
	}

	// Summary: the three questions first, then quantities and documents
	tab_summary(r) {
		const a = r.action;
		const tone = ["Delivered", "Ahead of schedule", "On track"].includes(r.risk) ? "ok" : ["Expected delay", "Overdue"].includes(r.risk) ? "bad" : "warn";
		const done = r.stages.filter((s) => s.state === "done").length;
		const kv = (k, v) => `<span class="k">${k}</span><span>${v}</span>`;
		const stat = (k, v, tip) => `<div class="somt-stat" ${tip ? `title="${esc(tip)}"` : ""}><div class="k">${k}</div><div class="v num">${v}</div></div>`;
		const dd = (n) => `${n} ${n === 1 ? __("day") : __("days")}`;
		const vtxt = r.variance == null ? "" : r.variance > 0 ? `${dd(r.variance)} ${__("late")}` : r.variance < 0 ? `${dd(-r.variance)} ${__("early")}` : __("on the committed date");
		const docs = [
			docChip("Sales Order", r.sales_order, "SO"), r.bom ? docChip("BOM", r.bom, "BOM") : "",
			...r.mwos.map((m) => docChip("Marketing WorkOrder", m.name, "Marketing WO")),
			...r.plans.map((p) => docChip("Manufacturing Plan", p.name, "Plan")),
			...r.production_plans.map((p) => docChip("Production Plan", p, "Production Plan")),
			...r.pwos.map((p) => docChip("Production WorkOrder", p.name, "Production WO")),
			...(r.draft_pwos || []).map((p) => docChip("Production WorkOrder", p, "Production WO (draft)")),
			...r.work_orders.map((w) => docChip("Work Order", w.name, "Work Order")),
			...r.delivery_notes.map((d) => docChip("Delivery Note", d, "DN")),
		].join("");
		return `<div class="somt-answers">
			<div class="somt-box ans">
				<div class="q">① ${__("Where is it now?")}</div>
				<div class="big">${pill(r.status, STATUS_COLOR[r.status])}</div>
				<div class="line">${__("Current step")}: <b>${esc(r.current_stage)}</b></div>
				<div class="line">${bar(r.progress, r.progress >= 100 ? "green" : "")}<span class="somt-small">${done} ${__("of")} ${r.stages.length} ${__("steps done")} · ${r.progress}%</span></div>
				<div class="line somt-small">${fnum(r.produced)} ${__("made")} · ${fnum(r.delivered)} ${__("delivered")} ${__("of")} ${fnum(r.qty)} ${esc(r.uom || "")}</div>
			</div>
			<div class="somt-box ans ans-${tone}">
				<div class="q">② ${__("What is blocking it?")}</div>
				<div class="big-t" title="${esc(a.text)}">${esc(a.bottleneck)}</div>
				<div class="somt-kv">
					${a.subject ? kv(__("Affected"), esc(a.subject)) : ""}
					${a.qty != null ? kv(__("Quantity"), `${fnum(a.qty)} ${esc(r.uom || "")}`) : ""}
					${r.status !== "Delivered" ? kv(__("Delivery impact"), vtxt ? `<span class="${r.variance > 0 ? "var-pos" : "var-neg"}">${vtxt}</span>` : esc(a.impact || __("Not known yet"))) : ""}
					${a.dept && a.dept !== "—" ? kv(__("Responsible"), esc(a.dept)) : ""}
					${a.doc ? kv(__("Document"), docChip(a.doc[0], a.doc[1], "")) : ""}
					${a.resolve ? kv(__("Resolved by"), `${fdate(a.resolve, true)} ${est()}`) : ""}
					${a.next ? kv(__("Next action"), `<b>${esc(a.next)}</b>`) : ""}
				</div>
			</div>
			<div class="somt-box ans">
				<div class="q">③ ${__("When can we deliver?")}</div>
				<div class="big-d">${r.expected_delivery ? fdate(r.expected_delivery, true) : __("Not known yet")}</div>
				<div class="line">${__("Committed")}: <b>${fdate(r.committed, true)}</b>${vtxt ? ` · <span class="${r.variance > 0 ? "var-pos" : "var-neg"}">${vtxt}</span>` : ""}</div>
				<div class="line">${pill(r.risk, RISK_COLOR[r.risk])} <span class="somt-small">${r.risk === "Delivered" ? "" : esc(r.confidence) + " " + __("confidence")}</span></div>
				${r.partial ? `<div class="line somt-small">${__("Partial")}: ${fnum(r.partial.qty)} ${__("by")} ${fdate(r.partial.date, true)}</div>` : ""}
				${r.order_lines > 1 ? `<div class="line somt-small">${__("Whole order")}: ${r.order_complete ? fdate(r.order_complete, true) : __("unknown")}</div>` : ""}
			</div>
		</div>
		<div class="somt-box somt-indicators" style="margin-top:12px">
			<div><span>${__("Manufacturing")}</span>${pill(r.status, STATUS_COLOR[r.status])}</div>
			<div><span>${__("Material")}</span>${pill(r.material_state, MAT_STATE[r.material_state])}</div>
			<div><span>${__("Procurement")}</span>${pill(r.procurement, PROC_COLOR[r.procurement])}</div>
			<div><span>${__("Operations")}</span>${pill(r.operation_status, r.operation_status.startsWith("Not started (late)") || r.operation_status.includes("late") ? "red" : r.operation_status === "Completed" ? "green" : r.operation_status === "Running" ? "blue" : "")}</div>
			<div><span>${__("Delivery risk")}</span>${pill(r.risk, RISK_COLOR[r.risk])}</div>
		</div>
		<div class="somt-grid2" style="margin-top:12px">
			<div class="somt-box"><h5>${__("Quantities")}</h5>
				<div class="somt-stats">
					${stat(__("Ordered"), fnum(r.qty) + " " + esc(r.uom || ""))}
					${stat(__("Produced"), fnum(r.produced))}
					${stat(__("Pending"), fnum(r.pending_production))}
					${stat(__("Delivered"), fnum(r.delivered))}
					${stat(__("Can make now"), r.makeable == null ? "—" : fnum(r.makeable), __("Units that can be made from the material this order already has"))}
					${stat(__("Material ready"), r.total_lines ? `${r.ready_lines}/${r.total_lines}` : "—", __("Material lines fully available"))}
					${stat(__("Planned"), fnum(r.planned_qty), __("Quantity on Production Plans (this line's share) / Marketing WorkOrders"))}
					${stat(__("Work order qty"), fnum(r.work_order_qty), __("Quantity on Work Orders (this line's share of combined ones)"))}
					${stat(__("Pending delivery"), fnum(r.pending_delivery))}
					${stat(__("FG in stock"), fnum(r.fg_stock), __("Finished goods of this item in all warehouses"))}
					${stat(__("FG reserved"), fnum(r.fg_reserved), __("Stock Reservation Entries against this Sales Order line (outstanding)"))}
					${stat(__("FG available"), fnum(r.fg_available), __("Finished-goods stock not reserved for other orders"))}
					${stat(__("Priority"), `#${r.priority_rank}`, __("Order in which this line gets stock and production capacity"))}
				</div>
			</div>
			<div class="somt-box"><h5>${__("Linked documents")}</h5><div class="somt-docs" style="margin-top:0">${docs}</div>
				<div class="somt-small" style="margin-top:10px">${__("BOM")}: <b>${esc(r.bom || "—")}</b>${r.bom_source ? ` (${__("from")} ${esc(r.bom_source)})` : ""}${r.boms.length > 1 ? ` · ${r.boms.length} ${__("BOMs on different Work Orders")}` : ""}</div>
				<div class="somt-small">${__("Materials from")}: ${esc(r.material_source || "—")} · ${__("Operations from")}: ${esc(r.operation_source || "—")}</div>
				<div style="margin-top:10px">${this.data.stock_reservation_enabled
					? `<a class="somt-btn sm" href="/app/sales-order/${encodeURIComponent(r.sales_order)}" target="_blank">${__("Reserve / unreserve stock on the Sales Order")} ↗</a>`
					: ""}</div></div>
		</div>`;
	}

	// Production: plans, work orders, dynamic operations, queue, quality
	tab_production(r) {
		return `<div class="somt-box"><h5>${__("Manufacturing steps")}</h5>${this.stage_chips(r)}
</div>
			${r.production_plan_rows.length ? `<div class="somt-box" style="margin-top:12px"><h5>${__("Production plans")}</h5>${this.plan_table(r)}</div>` : ""}
			${r.work_orders.length ? `<div class="somt-box" style="margin-top:12px"><h5>${__("Work orders & batches")}</h5>${this.wo_table(r)}</div>` : ""}
			<div class="somt-box" style="margin-top:12px"><h5>${__("Operations")} <span class="somt-small" style="text-transform:none;letter-spacing:0">${r.operation_source ? "· " + __("from") + " " + esc(r.operation_source) : ""}</span></h5>${this.ops_table(r)}</div>
			<div class="somt-box" style="margin-top:12px"><h5>${__("Production queue")}</h5>${this.tab_queue(r)}</div>
			<div class="somt-box" style="margin-top:12px"><h5>${__("Quality checks")}</h5>${this.tab_quality(r)}</div>`;
	}

	plan_table(r) {
		return `<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>${__("Plan")}</th><th>${__("Status")}</th><th>BOM</th><th class="r">${__("Planned")}</th><th class="r">${__("WO created")}</th><th class="r">${__("WO pending")}</th><th class="r">${__("Produced")}</th><th>${__("Planned start")}</th><th>${__("Sub-assemblies")}</th><th>${__("Material requests")}</th></tr></thead><tbody>
			${r.production_plan_rows.map((p) => `<tr><td>${docChip("Production Plan", p.plan, "")}${p.combined ? `<div class="somt-small">${__("combined plan")} · ${__("share")} ${Math.round(p.share * 100)}%</div>` : ""}</td>
				<td>${pill(p.status || "—", "")}</td><td>${docChip("BOM", p.bom, "")}</td><td class="r">${fnum(p.planned)}</td><td class="r">${fnum(p.wo_created)}</td><td class="r">${fnum(p.wo_pending)}</td><td class="r">${fnum(p.produced)}</td><td>${fdate(p.planned_start, true)}</td>
				<td>${p.sub_assemblies.length ? p.sub_assemblies.map((s) => `<div>${esc(s.item_code)} × ${fnum(s.qty)} <span class="somt-small">${esc(s.type || "")}${s.work_orders.length ? " · " + s.work_orders.map((w) => docChip("Work Order", w.name, "")).join("") : " · " + __("no WO")}</span></div>`).join("") : '<span class="faint">—</span>'}</td>
				<td>${p.material_requests.length ? p.material_requests.map((m) => docChip("Material Request", m.name, "") + `<span class="somt-small"> ${esc(m.status || "")}${m.draft ? " (" + __("draft") + ")" : ""}</span>`).join("<br>") : `<span class="faint">${__("none")}</span>`}</td></tr>`).join("")}
		</tbody></table></div>`;
	}

	wo_table(r) {
		return `<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>${__("Work order")}</th><th>${__("Status")}</th><th>BOM</th><th class="r">${__("Qty")}</th><th class="r">${__("Produced")}</th><th class="r">${__("Scrap")}</th><th>${__("Material transfer")}</th><th>${__("Warehouses (source → WIP → FG)")}</th><th>${__("Planned")}</th><th>${__("Actual")}</th><th>${__("Batches made")}</th></tr></thead><tbody>
			${r.work_orders.map((w) => `<tr><td>${docChip("Work Order", w.name, "")}${w.share < 1 ? `<div class="somt-small">${__("consolidated")} · ${__("this line")} ${Math.round(w.share * 100)}%</div>` : ""}</td>
				<td>${pill(w.status, OP_COLOR[w.status] || "")}</td><td>${docChip("BOM", w.bom, "")}<div class="somt-small">${w.multi_level ? __("multi-level") : __("single level")}</div></td>
				<td class="r">${fnum(w.qty)}</td><td class="r">${fnum(w.produced)}</td><td class="r">${fnum(w.scrap)}</td>
				<td>${w.skip_transfer ? `<span class="somt-small">${__("skip transfer — consumed from source")}</span>` : `${fnum(w.transferred)} / ${fnum(w.qty)}`}</td>
				<td class="somt-small">${esc(w.source_warehouse || "—")} → ${esc(w.skip_transfer ? "—" : w.wip_warehouse || "—")} → ${esc(w.fg_warehouse || "—")}</td>
				<td class="somt-small">${fdate(w.planned_start, true)} → ${fdate(w.planned_end, true)}</td><td class="somt-small">${fdate(w.actual_start, true)} → ${fdate(w.actual_end, true)}</td>
				<td>${w.batches.length ? w.batches.map((b) => `<div class="somt-small">${esc(b.batch || b.serial || __("no batch"))} · ${fnum(b.qty)} · ${docChip("Stock Entry", b.stock_entry, "")}</div>`).join("") : '<span class="faint">—</span>'}</td></tr>`).join("")}
		</tbody></table></div>`;
	}

	ops_table(r) {
		if (!r.operations.length) {
			return `<div class="somt-empty" style="padding:22px">${r.work_orders.length ? __("The Work Order has no operations — a valid setup where production is booked directly.") : __("No routing: the BOM has no operations and no Work Order exists yet. The forecast uses the manufacturing-time assumption.")}</div>`;
		}
		const planned = r.operation_source !== "Work Order";
		return `${planned ? `<div class="somt-small" style="margin-bottom:8px">${__("No Work Order yet — operations below come from the")} ${esc(r.operation_source)}; ${__("times are planned, not recorded.")}</div>` : ""}
			<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>#</th><th>${__("Operation")}</th><th>${__("Workstation")}</th><th>${__("Job cards")}</th><th>${__("Employees")}</th><th>${__("Batch")}</th>
			<th class="r">${__("Planned")}</th><th class="r"><span class="somt-help" title="${__("Job Cards in progress, not yet completed (derived)")}">${__("Processing")}</span></th><th class="r">${__("Completed")}</th><th class="r">${__("Pending")}</th><th class="r">${__("Scrap")}</th>
			<th class="r">${__("Planned min")}</th><th class="r">${__("Actual min")}</th><th class="r"><span class="somt-help" title="${__("Calculated: planned minutes × pending ÷ planned qty")}">${__("Remaining min")}</span></th>
			<th>${__("Planned start / end")}</th><th>${__("Actual start / end")}</th><th><span class="somt-help" title="${__("Finite-capacity schedule (estimate)")}">${__("Expected end")}</span></th><th>${__("Status")}</th></tr></thead><tbody>
			${r.operations.map((o) => `<tr data-jc-op="${esc(r.id)}|${esc(o.row_id)}" style="cursor:pointer">
				<td>${esc(o.sequence)}${o.parallel ? ` <span class="somt-small" title="${__("same sequence — runs in parallel")}">∥</span>` : ""}</td>
				<td><b>${esc(o.operation)}</b>${o.work_order ? `<div class="somt-small">${esc(o.work_order)}</div>` : ""}${bar(o.progress, o.progress >= 100 ? "green" : "orange")}</td>
				<td>${esc(o.workstation || "—")}<div class="somt-small">${esc(o.workstation_type || "")}</div></td>
				<td>${o.job_cards.length ? o.job_cards.length + (o.job_cards.some((j) => j.corrective) ? " " + __("(incl. corrective)") : "") : '<span class="faint">—</span>'}</td>
				<td class="somt-small">${esc(o.employees.join(", ") || "—")}</td><td class="somt-small">${esc(o.batches.join(", ") || "—")}</td>
				<td class="r">${fnum(o.planned_qty)}</td><td class="r">${fnum(o.processing_qty)}</td><td class="r">${fnum(o.completed_qty)}</td><td class="r">${fnum(o.pending_qty)}</td><td class="r">${fnum(o.scrap_qty)}</td>
				<td class="r">${fnum(o.time_in_mins)}</td><td class="r">${fnum(o.actual_mins)}</td><td class="r">${fnum(o.remaining_mins)}</td>
				<td class="somt-small">${fdate(o.planned_start)} → ${fdate(o.planned_end)}</td><td class="somt-small">${fdate(o.actual_start)} → ${fdate(o.actual_end)}</td>
				<td>${o.expected_end ? fdate(o.expected_end, true) + " " + est() : '<span class="faint">—</span>'}</td>
				<td>${pill(o.status, OP_COLOR[o.status] || "")}${o.qi_pending ? `<div class="somt-small" style="color:var(--somt-orange)">${__("inspection pending")}</div>` : ""}</td></tr>`).join("")}
		</tbody></table></div>`;
	}

	// Materials & purchasing: one section, three views
	tab_materials_section(r) {
		const sub = this.state.sub[r.id] || "materials";
		const views = [["materials", __("Materials")], ["purchasing", __("Purchasing")], ["bom", __("BOM")]];
		const body = { materials: () => this.tab_materials(r), purchasing: () => this.tab_procurement(r), bom: () => this.tab_bom(r) }[sub]();
		return `<div class="somt-subtabs">${views.map(([k, l]) => `<span class="${sub === k ? "on" : ""}" data-sub="${k}" data-id="${esc(r.id)}">${l}</span>`).join("")}</div>${body}`;
	}

	// Delivery: how the date is built, then the timeline
	tab_delivery(r) {
		const kv = (k, v) => `<span class="k">${k}</span><span>${v}</span>`;
		const fb = r.first_batch;
		return `<div class="somt-box"><h5>${__("Delivery forecast")}</h5>
				<div class="somt-kv two-col">
					${kv(__("Committed delivery"), `<b>${fdate(r.committed, true)}</b>`)}
					${kv(__("Material ready"), fdate(r.material_ready, true))}
					${kv(__("Production start"), `${fdate(r.prod_start, true)}${r.capacity_bound ? ` <span class="somt-small">(${__("waiting for capacity")})</span>` : ""}`)}
					${fb && fb.qty < r.pending_production ? kv(__("First batch"), `${fnum(fb.qty)} ${__("done")} ${fdate(fb.end, true)}`) : ""}
					${kv(__("Production done"), fdate(r.prod_end, true))}
					${r.partial ? kv(__("Partial delivery"), `${fnum(r.partial.qty)} ${__("by")} ${fdate(r.partial.date, true)}`) : ""}
					${kv(__("Final QC / packing"), `${fdate(r.qc_date)} / ${fdate(r.packed_date)}`)}
					${kv(__("Dispatch ready"), fdate(r.dispatch_date, true))}
					${kv(__("Customer delivery"), `<b>${fdate(r.expected_delivery, true)}</b>${r.expected_delivery && !r.transport_known && r.risk !== "Delivered" ? ` <span class="somt-small">(${__("transport not set")})</span>` : ""}`)}
					${kv(__("Variance"), r.variance == null ? "—" : `<span class="${r.variance > 0 ? "var-pos" : "var-neg"}">${r.variance > 0 ? "+" : ""}${r.variance} ${__("days")}</span>`)}
					${kv(__("Confidence"), esc(r.confidence))}
					${kv(__("Delivery risk"), pill(r.risk, RISK_COLOR[r.risk]))}
					${kv(__("Schedule basis"), r.schedule_basis === "workstations" ? __("workstation capacity") + ` · ${esc(r.workstations_used.join(", "))}` : r.schedule_basis ? __("assumption (no routing)") : "—")}
					${kv(__("Remaining work"), `${fnum(r.remaining_minutes)} ${__("min")} · ${r.mfg_days_used || "—"} ${__("working days")}`)}
				</div>
</div>
			<div class="somt-box" style="margin-top:12px"><h5>${__("Timeline")}</h5>${this.tab_timeline(r)}</div>`;
	}

	lifecycle(r) {
		const pts = [
			{ label: "Sales Order", done: true, date: r.order_date },
			{ label: "BOM", done: !!r.bom },
			{ label: "Plan", done: r.has_plan, date: r.mwos[0] && r.mwos[0].date },
			{ label: "Material ready", done: r.has_plan && r.ready_lines === r.total_lines, date: r.material_ready, est: true },
			{ label: "Work order", done: r.pwos.length > 0 || r.work_orders.length > 0, date: r.pwos[0] && r.pwos[0].date },
			{ label: "Operations", done: r.produced >= r.qty, date: r.prod_end, est: true },
			{ label: "Finished goods", done: r.produced >= r.qty, date: r.qc_date, est: true },
			{ label: "Delivery", done: r.delivered >= r.qty, date: r.expected_delivery, est: r.risk !== "Delivered" },
		];
		return this.flow(pts, null);
	}

	flow(pts, id) {
		return `<div class="somt-flow">${pts.map((p, i) => `${i ? `<div class="ln ${p.done ? "done" : ""}"></div>` : ""}
			<div class="st ${p.done ? "done" : p.driver ? "driver" : p.date ? "active" : ""} ${p.est && !p.done ? "est" : ""}" ${id ? `data-tl="${esc(id)}|${i}" title="${__("Click for details")}"` : ""}>
				<div class="dot">${p.done ? "✓" : p.commit ? "⚑" : i + 1}</div><div class="lbl">${esc(p.label)}</div>
				<div class="dt" ${p.late ? 'style="color:var(--somt-red)"' : ""}>${fdate(p.date)}</div>${p.dur != null ? `<div class="dt">${p.dur} d</div>` : ""}</div>`).join("")}</div>`;
	}

	timeline_points(r) {
		const t = this.data.today;
		const b = r.action ? r.action.bottleneck : "";
		const matDriver = !!r.material_ready && !["Previous manufacturing commitments", "Long manufacturing lead time", "Quality inspection / dispatch pending"].includes(b) && !b.startsWith("Planning") && !b.startsWith("None");
		const poDates = r.materials.flatMap((m) => [m.po_date, ...m.incoming.map((x) => x.po_date)]).filter(Boolean).sort();
		const pts = [
			{ key: "order", label: "Order", date: r.order_date, done: true },
			{ key: "procure", label: "Material procurement", date: poDates[0] || null, done: r.has_plan && r.ready_lines === r.total_lines, est: !poDates.length },
			{ key: "material", label: "Material ready", date: r.material_ready, done: r.has_plan && r.ready_lines === r.total_lines, est: true, driver: matDriver },
			{ key: "queue", label: "Production queue", date: r.prod_start, done: r.produced > 0, est: true, driver: r.capacity_bound },
			{ key: "mfg", label: "Manufacturing", date: r.prod_end, done: r.produced >= r.qty, est: true, driver: b === "Long manufacturing lead time" },
			{ key: "qc", label: "Quality inspection", date: r.qc_date, done: r.final_qc >= r.qty, est: true, driver: b === "Quality inspection / dispatch pending" },
			{ key: "pack", label: "Packing", date: r.packed_date, done: r.delivered >= r.qty, est: true },
			{ key: "dispatch", label: "Dispatch", date: r.dispatch_date, done: r.delivered >= r.qty, est: true },
			{ key: "delivery", label: "Customer delivery", date: r.expected_delivery, done: r.delivered >= r.qty, est: r.risk !== "Delivered" },
			{ key: "commit", label: "Committed", date: r.committed, commit: true, late: r.committed && r.committed < t && r.delivered < r.qty },
		];
		let prev = null;
		pts.forEach((p) => {
			p.dur = prev && p.date && !p.commit ? frappe.datetime.get_diff(p.date, prev) : null;
			if (p.date && !p.commit) prev = p.date;
			if (p.date && r.committed && !p.commit && !p.done && p.date > r.committed && ["mfg", "qc", "pack", "dispatch", "delivery"].includes(p.key)) p.late = true;
		});
		return pts;
	}

	tab_timeline(r) {
		const pts = this.timeline_points(r);
		const rows = pts.map((p, i) => `<tr data-tl="${esc(r.id)}|${i}" style="cursor:pointer"><td>${i + 1}</td><td><b>${esc(p.label)}</b>${p.driver ? ` ${pill(__("Drives delivery"), "red")}` : ""}</td>
				<td ${p.late ? 'style="color:var(--somt-red)"' : ""}>${fdate(p.date, true)}</td><td>${p.done ? pill(__("Done"), "green") : p.commit ? pill(__("Commitment"), "blue") : p.date ? (p.late ? pill(__("Late vs commitment"), "red") : pill(p.est ? __("Estimated") : __("Planned"), "purple")) : pill(__("Not available"), "")}</td>
				<td class="r">${p.dur != null ? p.dur + " d" : ""}</td></tr>`).join("");
		return `${this.flow(pts, r.id)}
			<div class="somt-legend"><span>✓ ${__("done")}</span><span>◌ ${__("dashed = estimate")}</span><span style="color:var(--somt-red)">● ${__("drives the delivery date")}</span></div>
			<div class="somt-mini-wrap" style="margin-top:12px"><table class="somt-mini"><thead><tr><th>#</th><th>${__("Stage")}</th><th>${__("Date")}</th><th>${__("State")}</th><th class="r">${__("Days from previous")}</th></tr></thead><tbody>${rows}</tbody></table></div>`;
	}

	tab_bom(r) {
		if (!r.bom) return `<div class="somt-empty">${__("No BOM is linked to this order line.")}</div>`;
		const c = this.state.bom[r.id];
		if (!c) return `<div class="somt-loading" data-bom="${esc(r.id)}">${__("Loading BOM…")}</div>`;
		if (c.error) return `<div class="somt-empty">${__("Could not load the BOM.")}</div>`;
		const status = {};
		r.materials.forEach((m) => (status[m.item_code] = m));
		const node = (n) => {
			const m = status[n.item_code];
			const stock = c.stock[n.item_code] || 0;
			const tag = m ? (m.shortage > 0 ? pill(`${__("Short")} ${fnum(m.shortage)}`, "red") : pill(__("Covered"), "green")) : "";
			const kids = n.children && n.children.length;
			return `<div class="node ${kids ? "closed" : ""}"><div class="row-n">
				<span class="tg">${kids ? "▸" : "·"}</span>
				<span class="code">${esc(n.item_code)}</span><span class="name">${esc(n.item_name || "")}</span>
				<span class="q num">${fnum(n.qty)} ${esc(n.uom || "")}</span>
				<span class="s num" title="${__("Stock in all warehouses")}">${__("Stock")} ${fnum(stock)}</span>
				${m ? pill(m.kind, "plain") : ""}${tag}${n.bom ? " " + docChip("BOM", n.bom, "") : ""}</div>
				${kids ? `<div class="kids">${n.children.map(node).join("")}</div>` : ""}</div>`;
		};
		return `<div class="somt-toolbar"><span class="somt-small">${docChip("BOM", r.bom, "BOM")} ${__("for")} <b>${fnum(c.qty)}</b> ${__("units · click ▸ to expand sub-assemblies")}</span>
			<button class="somt-btn sm" onclick="$(this).closest('.somt-detail').find('.somt-tree .node').removeClass('closed')">${__("Expand all")}</button>
			<button class="somt-btn sm" onclick="$(this).closest('.somt-detail').find('.somt-tree .node').addClass('closed')">${__("Collapse all")}</button></div>
			<div class="somt-tree">${c.tree.map(node).join("")}</div>${c.truncated ? `<div class="somt-small">${__("Very large BOM — only the first 3000 lines are shown.")}</div>` : ""}`;
	}

	load_bom(r) {
		if (!r.bom || this.state.bom[r.id]) return;
		this.state.bom[r.id] = null;
		frappe.call({ method: `${SOMT_API}.get_bom_tree`, args: { bom: r.bom, qty: r.qty } })
			.then((res) => (this.state.bom[r.id] = res.message))
			.catch(() => (this.state.bom[r.id] = { error: true }))
			.then(() => this.render_modal());
	}

	tab_materials(r) {
		if (!r.has_plan) return `<div class="somt-empty">${__("No BOM, Work Order or Manufacturing Plan for this order line yet, so the material requirement is unknown.")}</div>`;
		if (!r.materials.length) return `<div class="somt-empty">${__("The plan / Work Order has no material lines.")}</div>`;
		const shortOnly = this.state.shortOnly[r.id] !== false;
		const list = r.materials.map((m, i) => [m, i]).filter(([m]) => !shortOnly || m.shortage > 0 || this.raw_hit(m));
		const kinds = ["Purchase", "Casting", "Subcontract"].map((k) => {
			const ls = r.materials.filter((m) => m.kind === k);
			return ls.length ? `<span class="somt-small">${k}: <b>${ls.filter((m) => m.shortage <= 0).length}/${ls.length}</b> ${__("ready")}</span>` : "";
		}).join(" · ");
		const scaled = r.materials.some((m) => m.factor !== 1);
		const link = (kind, i, v, title) => (v > 0 ? `<a data-drill="${kind}|${esc(r.id)}|${i}" title="${esc(title)}">${fnum(v)}</a>` : '<span class="faint">0</span>');
		const H = (t, tip) => `<th class="r"><span class="somt-help" title="${esc(tip)}">${t}</span></th>`;
		return `<div class="somt-toolbar"><span class="seg"><span data-id="${esc(r.id)}" data-v="1" class="${shortOnly ? "on" : ""}">${__("Short only")}</span><span data-id="${esc(r.id)}" data-v="0" class="${!shortOnly ? "on" : ""}">${__("All lines")}</span></span>${kinds}
			${scaled ? `<span class="somt-small" style="color:var(--somt-orange)">${__("Plan quantities are for 1 unit; scaled to the order quantity.")}</span>` : ""}
			<span class="somt-small">${__("Source")}: ${esc(r.material_source || "—")}</span></div>
			<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr>
				<th>${__("Type")}</th><th>${__("Raw material")}</th><th>UOM</th>
				${H(__("Required"), __("BOM requirement for the full order quantity"))}
				${H(__("Actual stock"), __("Physical stock in all warehouses (Bin actual qty). Click for warehouses."))}
				${H(__("Projected"), __("Bin projected qty — includes ordered / planned / reserved quantities. Shown for reference; never used as physical stock."))}
				${H(__("Reserved · this order"), __("Real flowcon Stock Reservation for this order"))}
				${H(__("Reserved · other orders"), __("Real Stock Reservations of other orders + ERPNext Stock Reservation Entries. Click for details."))}
				${H(__("Allocated to earlier"), __("SIMULATED: free stock / incoming PO qty given to higher-priority orders. Click for details."))}
				${H(__("Unallocated"), __("Free stock after real reservations, QC-accepted and in-transfer quantities (simulated pool)"))}
				${H(__("Usable · this order"), __("Reserved + QC-accepted + consumed + simulated free-stock allocation"))}
				${H(__("WIP / consumed"), __("Already sent to WIP or a subcontractor (Stock Reservation consumed qty)"))}
				${H(__("Remaining"), __("Required minus what this order already holds"))}
				${H(__("Shortage"), __("Required minus usable"))}
				${H(__("Incoming"), __("Open PO quantity allocated to this order (own PO first, then by priority). Click for POs."))}
				<th>${__("Available by")}</th><th>${__("Status")}</th></tr></thead><tbody>
				${list.length ? list.map(([m, i]) => `<tr class="${m.shortage > 0 ? "short" : ""} ${this.raw_hit(m) ? "hl" : ""}">
					<td>${pill(m.kind, "plain")}</td>
					<td><b>${esc(m.item_code)}</b><div class="somt-small" style="max-width:240px">${esc(m.item_name || "")}</div></td>
					<td>${esc(m.uom || "")}</td>
					<td class="r num" ${m.factor !== 1 ? `title="${fnum(m.plan_required)} × ${fnum(m.factor)}"` : ""}>${fnum(m.required)}</td>
					<td class="r num">${link("stock", i, m.actual_stock, __("Warehouses"))}</td>
					<td class="r num faint">${fnum(m.projected)}</td>
					<td class="r num">${fnum(m.reserved_own)}</td>
					<td class="r num">${link("others", i, m.reserved_others, __("Real reservations"))}</td>
					<td class="r num" style="color:var(--somt-purple)">${link("earlier", i, m.earlier_alloc + m.earlier_incoming, __("Simulated allocation"))}</td>
					<td class="r num">${fnum(m.unallocated)}</td>
					<td class="r num">${fnum(m.usable)}${m.alloc_stock ? `<div class="est">${fnum(m.alloc_stock)} ${__("simulated")}</div>` : ""}</td>
					<td class="r num">${fnum(m.consumed)}</td>
					<td class="r num">${fnum(m.remaining)}</td>
					<td class="r num" ${m.shortage > 0 ? 'style="color:var(--somt-red);font-weight:600"' : ""}>${fnum(m.shortage)}</td>
					<td class="r num">${link("incoming", i, m.incoming_qty, __("Purchase orders"))}</td>
					<td>${m.shortage > 0 ? `<span class="somt-help" title="${esc(m.ready_basis)}">${fdate(m.ready_date, true)}</span><div>${m.confirmed ? est(__("supplier date")) : est()}</div>` : '<span class="faint">—</span>'}</td>
					<td>${pill(m.proc_status, LINE_COLOR[m.proc_status])}<div class="somt-small">${esc(m.source_status)}</div></td>
				</tr>`).join("") : `<tr><td colspan="17" class="somt-empty" style="padding:20px">${__("All material lines are covered.")}</td></tr>`}
			</tbody></table></div>
`;
	}

	tab_procurement(r) {
		if (!r.has_plan) return `<div class="somt-empty">${__("No Manufacturing Plan yet — nothing to procure has been identified.")}</div>`;
		const list = r.materials.filter((m) => m.shortage > 0 || m.purchase_order || m.purchase_requisition || m.incoming.length);
		if (!list.length) return `<div class="somt-empty">${__("No shortages and no open procurement documents for this order line.")}</div>`;
		const c = r.proc_counts;
		return `<div class="somt-toolbar">${Object.keys(c).map((k) => pill(`${k}: ${c[k]}`, LINE_COLOR[k])).join(" ") || pill(__("No shortage"), "green")}</div>
			<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr>
				<th>${__("Material")}</th><th class="r">${__("Shortage")}</th><th>${__("Material Request")}</th><th>${__("Requisition")}</th><th class="r">${__("Requested")}</th>
				<th>${__("Purchase / Subcontract order")}</th><th>${__("Supplier")}</th><th class="r">${__("Ordered")}</th><th class="r">${__("Received")}</th><th class="r">${__("Pending")}</th>
				<th>${__("Receipts")}</th><th class="r">${__("Lead time")}</th><th>${__("PO date")}</th><th>${__("Supplier due")}</th><th>${__("Available by")}</th><th>${__("Status")}</th></tr></thead><tbody>
				${list.map((m) => {
					const pos = [m.purchase_order, ...m.incoming.map((x) => x.po)].filter((v, i, a) => v && a.indexOf(v) === i);
					return `<tr class="${m.shortage > 0 ? "short" : ""}">
					<td><b>${esc(m.item_code)}</b><div class="somt-small">${esc(m.kind)}${m.reservation ? ` · ${docChip("Stock Reservation", m.reservation, "SR")}` : ""}</div></td>
					<td class="r num">${fnum(m.shortage)}</td>
					<td>${m.material_requests.length ? m.material_requests.map((x) => docChip("Material Request", x.name, "MR") + `<div class="somt-small">${fnum(x.pending)} ${__("pending · not incoming")}</div>`).join("") : '<span class="faint">—</span>'}</td>
					<td>${m.purchase_requisition ? docChip("Purchase Requisition", m.purchase_requisition, "PREQ") : '<span class="faint">—</span>'}</td>
					<td class="r num">${fnum(m.requested)}</td>
					<td>${pos.map((p) => { const inc = m.incoming.find((x) => x.po === p); return docChip((inc && inc.doctype) || "Purchase Order", p, inc && inc.doctype === "Subcontracting Order" ? "SCO" : "PO"); }).join("")}${m.subcontracting_order ? docChip("Subcontracting Order", m.subcontracting_order, "SCO") : ""}${!pos.length && !m.subcontracting_order ? '<span class="faint">—</span>' : ""}
						${m.incoming.length ? `<div class="somt-small">${m.incoming.map((x) => `${fnum(x.qty)} ${__("from")} ${esc(x.po)}${x.owned ? "" : " (" + __("shared") + ")"}`).join("<br>")}</div>` : ""}</td>
					<td>${esc(m.supplier || (m.incoming[0] && m.incoming[0].supplier) || "—")}</td>
					<td class="r num">${fnum(m.ordered)}</td><td class="r num">${fnum(m.received)}</td><td class="r num">${fnum(Math.max(m.ordered - m.received, 0))}</td>
					<td>${m.receipts.length ? m.receipts.map((x) => docChip(x.doctype || "Purchase Receipt", x.name, x.doctype === "Purchase Invoice" ? "PI" : "PR") + `<div class="somt-small">${fnum(x.qty)}${x.rejected ? " · " + fnum(x.rejected) + " " + __("rejected") : ""} · ${fdate(x.date)}</div>`).join("") : '<span class="faint">—</span>'}</td>
					<td class="r num" title="${esc(m.lead_src)}">${m.lead_days} d<div class="somt-small">${esc(m.lead_src)}</div></td>
					<td>${fdate(m.po_date || (m.incoming[0] && m.incoming[0].po_date), true)}</td>
					<td ${m.proc_status === "Overdue" ? 'style="color:var(--somt-red)"' : ""}>${fdate(m.po_due || (m.incoming[0] && m.incoming[0].due), true)}</td>
					<td>${m.shortage > 0 ? `<span class="somt-help" title="${esc(m.ready_basis)}">${fdate(m.ready_date, true)}</span><div>${m.confirmed ? est(__("supplier date")) : est()}</div>` : '<span class="faint">—</span>'}</td>
					<td>${pill(m.proc_status, LINE_COLOR[m.proc_status])}${m.received > 0 && m.shortage > 0 && m.earlier_alloc > 0 ? `<div class="somt-small">${__("received stock went to earlier orders")}</div>` : ""}</td>
				</tr>`;
				}).join("")}
			</tbody></table></div>`;
	}

	tab_queue(r) {
		if (!r.queue_position) {
			const msg = ["Delivered", "Ready for Dispatch", "Partially Delivered"].includes(r.status)
				? __("Production is finished for this line, so it is not in the queue.")
				: __("The material need of this line is not known yet, so it cannot be scheduled.");
			return `<div class="somt-empty">${msg}</div>`;
		}
		const s = this.data.settings;
		const basis = r.schedule_basis === "workstations"
			? `${__("Scheduled on workstation capacity")} (${esc(r.workstations_used.join(", "))}) · ${fnum(r.remaining_minutes)} ${__("remaining operation minutes")}`
			: `${__("No routing — assumed")} ${s.mfg_days} ${__("working days per line")}, ${s.parallel_jobs} ${__("lines at once")}`;
		const intro = `<div class="somt-small" style="margin-bottom:8px">${__("Queue position")} <b>${r.queue_position}</b> · ${basis}.
			${__("Material ready")} ${fdate(r.material_ready, true)}, ${__("capacity free")} ${fdate(r.slot_free, true)} → ${__("start")} <b>${fdate(r.prod_start, true)}</b> · ${r.mfg_days_used || "—"} ${__("working days")}.</div>`;
		if (!r.ahead.length) return intro + `<div class="somt-empty" style="padding:24px">${__("No earlier commitment is in production when this line could start.")}</div>`;
		return intro + `<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>${__("Priority")}</th><th>${__("Sales Order")}</th><th>${__("Customer")}</th><th>${__("Item")}</th><th>${__("Status")}</th><th>${__("Shared workstations")}</th><th>${__("Production start")}</th><th>${__("Production done")}</th><th>${__("Committed")}</th></tr></thead><tbody>
			${r.ahead.map((o) => `<tr><td>#${o.rank}</td><td>${o.sales_order === "Restricted order" ? `<span class="faint">${__("Restricted order")}</span>` : docChip("Sales Order", o.sales_order, "SO")}</td><td>${esc(o.customer)}</td><td>${esc(o.item_code)}</td><td>${pill(o.status, STATUS_COLOR[o.status])}</td><td class="somt-small">${esc((o.workstations || []).join(", "))}</td><td>${fdate(o.start, true)}</td><td>${fdate(o.end, true)} ${est()}</td><td>${fdate(o.committed, true)}</td></tr>`).join("")}
		</tbody></table></div>`;
	}

	tab_quality(r) {
		if (!r.quality.length) return `<div class="somt-empty">${__("No quality checks recorded against this order's Marketing WorkOrder.")}</div>`;
		const col = { Accepted: "green", Rejected: "red", Incomplete: "orange" };
		return `<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>${__("Quality check")}</th><th>${__("Item")}</th><th>${__("Level")}</th><th>${__("Date")}</th><th>${__("Result")}</th></tr></thead><tbody>
			${r.quality.map((q) => `<tr><td>${docChip("TS Quality Checking", q.name, "QC")}${q.draft ? ` <span class="somt-small">${__("draft")}</span>` : ""}</td><td>${esc(q.item_code)}</td><td>${esc(q.level || "—")}</td><td>${fdate(q.date, true)}</td><td>${pill(q.status, col[q.status])}</td></tr>`).join("")}
		</tbody></table></div>`;
	}

	// ---------------------------------------------------------------- views, live updates
	// Shop floor → Sales Order tracker: open the matching order line's detail panel
	goto_order(so, wo) {
		if (!this.data) return;
		if (!wo && this.floor) {
			for (const w of this.floor.workstations) {
				const j = [w.active, ...w.queue].find((x) => x && x.sales_order === so && x.work_order);
				if (j) { wo = j.work_order; break; }
			}
		}
		const rows = this.data.rows.filter((r) => r.sales_order === so);
		if (!rows.length) return frappe.show_alert({ message: __("{0} is not in the tracker", [so]), indicator: "orange" });
		const hasWo = (r) => wo && [...(r.work_orders || []), ...(r.pwos || [])].some((x) => (x.name || x) === wo);
		const row = rows.find(hasWo) || rows[0];
		this.close_drawer();
		this.switch_view("orders");
		// make sure the row is visible in the table
		if (!this.filtered().some((r) => r.id === row.id)) {
			this.state.filters = {};
			this.state.kpi = null;
			this.$root.find("[data-f]").val("");
		}
		this.state.tabs[row.id] = "summary";
		this.render();
		this.open_modal(row.id);
		setTimeout(() => { const el = this.$root.find(".somt-modal-bg")[0]; if (el) el.scrollIntoView({ behavior: "smooth", block: "start" }); }, 50);
	}

	switch_view(view) {
		this.state.view = view;
		this.$root.find(".somt-views span").removeClass("on").filter(`[data-view=${view}]`).addClass("on");
		this.$root.find(".somt-orders").toggle(view === "orders");
		this.$root.find(".somt-floor").toggle(view === "floor");
		if (view === "floor") this.floor ? this.render_floor() : this.load_floor();
		this.render_live();
	}

	setup_realtime() {
		// Committed document changes arrive through Frappe Realtime (list_update); polling is the fallback.
		["Job Card", "Work Order", "Stock Entry", "Workstation", "Downtime Entry", "Purchase Receipt", "Delivery Note", "Sales Order"].forEach((dt) => {
			try { frappe.realtime.doctype_subscribe(dt); } catch (e) { /* older socket clients */ }
		});
		this._on_update = frappe.utils.debounce(() => {
			if (!this.state.live) return;
			if (this.state.view === "floor") this.load_floor(true);
			else this.refresh(true);
		}, 3000);
		frappe.realtime.on("list_update", (d) => {
			if (d && ["Job Card", "Work Order", "Stock Entry", "Workstation", "Downtime Entry", "Purchase Receipt", "Delivery Note", "Sales Order", "Purchase Order", "Material Request"].includes(d.doctype)) this._on_update();
		});
		this.poll_seconds = cint(localStorage.getItem("somt_poll") || 60);
		this._poll = setInterval(() => {
			if (!this.state.live || document.hidden) return;
			if (this.state.view === "floor") this.load_floor(true);
		}, this.poll_seconds * 1000);
		this._tick = setInterval(() => this.render_live(), 10000);
	}

	toggle_live() {
		this.state.live = !this.state.live;
		this.render_live();
	}

	render_live() {
		const last = this.state.view === "floor" ? this.last_floor : this.last_orders;
		const age = last ? Math.round((Date.now() - last.getTime()) / 1000) : null;
		const stale = this.state.view === "floor" && age != null && age > 2 * (this.poll_seconds || 60);
		const when = last ? `${String(last.getHours()).padStart(2, "0")}:${String(last.getMinutes()).padStart(2, "0")}:${String(last.getSeconds()).padStart(2, "0")}` : "—";
		this.$root.find(".somt-live").html(`<span class="somt-small">${__("Updated")} ${when}${stale ? ` · <b style="color:var(--somt-red)">${__("stale")}</b>` : ""}</span>`);
	}

	load_floor(silent, badge_only) {
		const $f = this.$root.find(".somt-floor");
		if (!silent) $f.html(`<div class="somt-loading">${__("Loading shop-floor activity…")}</div>`);
		return frappe.call({ method: `${SOMT_API}.get_shop_floor` }).then((r) => {
			this.floor = r.message;
			this.last_floor = new Date();
			const open = this.floor.totals.open_alerts;
			this.$root.find(".somt-views .vbadge").text(open || "").toggle(!!open);
			if (badge_only && this.state.view !== "floor") return;
			this.render_floor();
			this.render_live();
			if (this.state.ws_open) this.show_workstation(this.state.ws_open);
		}).catch(() => $f.html(`<div class="somt-empty">${__("Could not load shop-floor data. You need read access to Job Cards.")}</div>`));
	}

	render_floor() {
		const d = this.floor;
		if (!d) return;
		const ff = this.state.floorFilters;
		const lines = [...new Set(d.workstations.map((w) => w.line).filter(Boolean))].sort();
		const sel = (k, label, values) => `<div class="somt-dd" data-fkey="${k}" data-ph="${esc(label)}" data-opts="${esc(JSON.stringify(values))}"></div>`;
		const ws = d.workstations.filter((w) => (!ff.line || w.line === ff.line) && (!ff.activity || w.activity === ff.activity) && (!ff.ws || w.name === ff.ws));
		const alerts = d.alerts.filter((a) => (!ff.severity || a.severity === ff.severity) && (!ff.ws || a.workstation === ff.ws) && (ff.show_resolved || a.status !== "Resolved"));
		const t = d.totals;
		const ACT_LABEL = { Breakdown: "Down", Offline: "Offline" };
		const card = (w) => {
			const a = w.active;
			const pct = w.target_qty ? Math.round((w.good_qty / w.target_qty) * 1000) / 10 : null;
			const pc = pct == null ? "" : pct >= 60 ? "green" : pct >= 45 ? "orange" : "red";
			const rate = w.rate_per_min != null ? `${fnum(w.rate_per_min)} pcs/min` : w.std_rate_per_min != null ? `${fnum(w.std_rate_per_min)} pcs/min*` : "—";
			return `<div class="somt-ws2 act-${w.activity.toLowerCase()} ${this.state.ws_open === w.name ? "sel" : ""}" data-ws="${esc(w.name)}" title="${__("Click for active job, operator and queue")}">
				<div class="wtop"><span class="wicon">${ICON.factory}</span>${pill(ACT_LABEL[w.activity] || w.activity, ACT_COLOR[w.activity])}</div>
				<div class="wname">${esc(w.name)}</div>
				<div class="somt-small">${esc([w.type, w.line].filter(Boolean).join(" · ") || __("Workstation"))}</div>
				<div class="somt-small" style="margin-top:10px">${__("Shift output")}</div>
				<div class="wout"><b>${fnum(w.good_qty)}</b><span>/ ${w.target_qty == null ? "—" : fnum(Math.round(w.target_qty))} ${__("pcs")}</span><em>${pct == null ? "" : pct + "%"}</em></div>
				${bar(pct || 0, pc)}
				<div class="wjob">${a ? `<div class="ell"><b>${a.sales_order ? `<a class="so-go" data-doc="Sales Order" data-name="${esc(a.sales_order)}" data-wo="${esc(a.work_order || "")}">${esc(a.sales_order)}</a>` : "—"}</b> · ${esc(a.item_name || a.item || "")}</div>
					<div class="somt-small">${esc(a.operation)} · ${__("ERP posted")} ${fnum(a.posted)}/${fnum(a.for_qty)}</div>` : `<div><b>${__("No active order")}</b></div><div class="somt-small">${__("No linked job")}</div>`}</div>
				<div class="wfoot"><span>${esc(w.operator || "—")}</span><span>${w.note ? esc(w.note) : rate}</span></div>
			</div>`;
		};
		this.$root.find(".somt-floor").html(`
			<div class="somt-filters" style="margin-top:10px">
				${sel("line", __("All production lines"), lines)}
				${sel("ws", __("All workstations"), d.workstations.map((w) => w.name))}
				${sel("activity", __("All activity"), ["Running", "Idle", "Paused", "Setup", "Maintenance", "Breakdown", "Offline", "Unknown"])}
				${sel("severity", __("All alert levels"), ["High", "Medium", "Low"])}
				<label class="somt-small" style="display:flex;gap:5px;align-items:center;margin:0"><input type="checkbox" data-ff="show_resolved" ${ff.show_resolved ? "checked" : ""} onchange="this.value=this.checked?'1':''"> ${__("Show resolved")}</label>
				<a class="somt-reset" data-act="floor-reset">${__("Reset")}</a>
				<span class="label">${__("Shift")}: <b>${d.shift ? esc(d.shift.name) : __("none configured")}</b></span>
				<button class="somt-btn" data-act="floor-refresh">${ICON.refresh} ${__("Refresh")}</button>
			</div>
			<div class="somt-kpirow f5">
				<div class="somt-kpi2 c-green static"><div class="kt"><span class="l">${__("Running")}</span></div><div class="v">${t.running}</div><div class="s">${__("Workstations")}</div></div>
				<div class="somt-kpi2 c-blue static"><div class="kt"><span class="l">${__("Idle")}</span></div><div class="v">${t.idle}</div><div class="s">${__("Workstations")}</div></div>
				<div class="somt-kpi2 c-red static"><div class="kt"><span class="l">${__("Down / offline")}</span></div><div class="v">${t.down}</div><div class="s">${__("Workstations")}</div></div>
				<div class="somt-kpi2 c-green static"><div class="kt"><span class="l">${__("Good output today")}</span></div><div class="v">${fnum(t.good_qty)}</div><div class="s">${__("Completed qty")}</div></div>
				<div class="somt-kpi2 c-orange static"><div class="kt"><span class="l">${__("Open alerts")}</span></div><div class="v">${t.open_alerts}</div><div class="s">${__("See alerts below")}</div></div>
			</div>
			<div class="somt-floor-grid">
				<div><div class="somt-ws-head"><b>${__("Machine & workstation status")}</b><span class="somt-small">${ws.length} ${__("of")} ${d.workstations.length} ${__("workstations")}</span></div>
				<div class="somt-ws-grid">${ws.length ? ws.map(card).join("") : `<div class="somt-empty">${__("No workstations match.")}</div>`}</div></div>
				${this.floor_queue_table(ws)}
				${this.alerts_table(alerts)}
			</div>`);
		this.$root.find(".somt-floor .somt-dd").each((_, el) => {
			const $el = $(el);
			this.make_dd($el, "data-ff", $el.data("fkey"), $el.data("ph"), $el.data("opts") || [], ff[$el.data("fkey")]);
		});
	}

	alerts_table(alerts) {
		const PER_ROW = 4;
		const shown = Math.max(this.state.alerts_shown || PER_ROW, PER_ROW);
		const tm = (v) => (v ? esc(fdate(String(v).slice(0, 10), true).replace(/ \d{4}$/, "") + " " + String(v).slice(11, 16)) : "");
		const short = (a) => {
			const t = String(a.title || "");
			if (a.type === "Operation delayed") return __("Past planned finish");
			if (a.type === "Material unavailable") { const m = t.match(/(\d+) material/); return m ? `${m[1]} ${__("material(s) not in stock")}` : __("Material not in stock"); }
			if (a.type === "Work Order overdue") return __("Past expected delivery");
			if (a.type === "Production below target") { const i = t.indexOf(": "); return esc((i >= 0 ? t.slice(i + 2) : t).replace(/\s*\(.*\)$/, "")); }
			if (a.type === "Upcoming operation") return __("Due to start");
			return esc(t);
		};
		const where = (a) => [a.workstation, a.operation].filter(Boolean).map(esc).join(" · ");
		const card = (a) => `<div class="somt-alert sev-${a.severity.toLowerCase()} st-${a.status.toLowerCase()}" title="${esc(a.title)}">
				<div class="ah">${pill(a.severity, SEV_COLOR[a.severity])}<b>${esc(a.type)}</b><span class="somt-small tm">${tm(a.when)}</span></div>
				<div class="at">${where(a) ? `<span class="wh">${where(a)}</span> · ` : ""}${short(a)}</div>
				${a.reference_name && a.reference_name !== a.workstation ? `<div class="ad"><a class="nlink" data-doc="${esc(a.reference_doctype)}" data-name="${esc(a.reference_name)}">${esc(a.reference_name)}</a></div>` : ""}
				<div class="aa">${pill(a.status, a.status === "Resolved" ? "green" : a.status === "Acknowledged" ? "blue" : "red",
					a.resolved_by ? `${__("Resolved by")} ${a.resolved_by} ${(a.resolved_on || "").slice(0, 16)}` : a.acknowledged_by ? `${__("Acknowledged by")} ${a.acknowledged_by} ${(a.acknowledged_on || "").slice(0, 16)}` : "")}
					<span class="spacer"></span>
					${a.status === "Open" ? `<button class="somt-btn sm" data-alert="acknowledge|${esc(a.key)}">${__("Acknowledge")}</button>` : ""}
					${a.status !== "Resolved" ? `<button class="somt-btn sm" data-alert="resolve|${esc(a.key)}">${__("Resolve")}</button>` : `<button class="somt-btn sm" data-alert="reopen|${esc(a.key)}">${__("Reopen")}</button>`}</div>
			</div>`;
		const more = alerts.length - shown;
		return `<div class="somt-box somt-alerts"><h5>${__("Alerts")} (${alerts.length})</h5>
			${alerts.length ? `<div class="somt-alert-grid">${alerts.slice(0, shown).map(card).join("")}</div>
			${alerts.length > PER_ROW ? `<div class="somt-alert-more">
				${more > 0 ? `<a data-act="alerts-more">${__("See more")} (${more}) ▾</a>` : ""}
				${shown > PER_ROW ? `<a data-act="alerts-less">${__("See less")} ▴</a>` : ""}</div>` : ""}`
			: `<div class="somt-empty" style="padding:24px">${__("No alerts.")}</div>`}
		</div>`;
	}

	floor_queue_table(ws) {
		const tm = (s) => (s ? esc(fdate(String(s).slice(0, 10), true).replace(/ \d{4}$/, "") + " " + String(s).slice(11, 16)) : "—");
		const ACT_LABEL = { Breakdown: "Down" };
		const rows = [];
		ws.forEach((w) => {
			if (w.active) rows.push({ w, q: w.active, active: true });
			w.queue.forEach((q) => rows.push({ w, q, active: false }));
		});
		const link = (dt, n) => (n ? `<a class="nlink" data-doc="${esc(dt)}" data-name="${esc(n)}">${esc(n)}</a>` : '<span class="faint">—</span>');
		return `<div class="somt-card somt-fq">
			<div class="somt-card-head"><div><h4>${__("Active jobs & production queue")}</h4>
				<div class="somt-small">${__("Linked work orders and the remaining operation workload")}</div></div>
				<div class="spacer"></div><span class="somt-small">${rows.length} ${__("jobs")}</span></div>
			<div class="somt-scroll"><table class="somt-table somt-neat somt-fqt"><thead><tr class="col-row">
				<th>${__("Workstation")}</th><th>${__("Active machine state")}</th><th>${__("Sales order")}</th><th>${__("Product")}</th><th>${__("Operation")}</th>
				<th>${__("Work order(s)")}</th><th class="num">${__("Remaining qty")}</th><th>${__("Scheduled start")}</th><th>${__("Scheduled end")}</th><th class="num">${__("Hours")}</th>
			</tr></thead><tbody>${rows.length ? rows.map(({ w, q, active }) => `<tr class="${active ? "is-active" : ""}">
				<td><a class="nlink" data-ws-open="${esc(w.name)}">${esc(w.name)}</a></td>
				<td>${pill(ACT_LABEL[w.activity] || w.activity, ACT_COLOR[w.activity])}${active ? ` <span class="somt-small">${__("active job")}</span>` : ""}</td>
				<td>${q.sales_order ? `<a class="nlink" data-doc="Sales Order" data-name="${esc(q.sales_order)}" data-wo="${esc(q.work_order || "")}">${esc(q.sales_order)}</a>` : '<span class="faint">—</span>'}</td>
				<td class="ell" title="${esc(q.item_name || q.item || "")}">${esc(q.item_name || q.item || "—")}</td>
				<td>${esc(q.operation || "—")}</td>
				<td>${link("Work Order", q.work_order)} <span class="somt-small faint">·</span> <a class="jc" data-doc="Job Card" data-name="${esc(q.job_card)}">${esc(q.job_card)}</a></td>
				<td class="num">${fnum(q.qty != null ? q.qty : (q.for_qty || 0) - (q.posted || 0))}</td>
				<td>${tm(q.expected_start)}</td><td>${tm(q.expected_end)}</td>
				<td class="num">${q.hours != null ? fnum(q.hours) : "—"}</td></tr>`).join("")
				: `<tr><td colspan="10" class="somt-empty">${__("No active or queued Job Cards.")}</td></tr>`}</tbody></table></div></div>`;
	}

	show_workstation(name) {
		const w = this.floor && this.floor.workstations.find((x) => x.name === name);
		if (!w) return;
		this.state.ws_open = name;
		const a = w.active;
		const box = (k, v) => `<div class="mbox"><div class="k">${k}</div><div class="v">${v}</div></div>`;
		const t = (s) => (s ? esc(fdate(String(s).slice(0, 10), true).replace(/ \d{4}$/, "") + " " + String(s).slice(11, 16)) : "—");
		const rate = w.rate_per_min != null ? `${fnum(w.rate_per_min)} pcs/min` : w.std_rate_per_min != null ? `${fnum(w.std_rate_per_min)} pcs/min (${__("standard")})` : "—";
		// "SO / line" for a job: the order line that owns the job's work order
		const so_line = (j) => {
			if (!j.sales_order) return null;
			const rows = (this.data ? this.data.rows : []).filter((r) => r.sales_order === j.sales_order);
			const r = rows.find((x) => [...(x.work_orders || []), ...(x.pwos || [])].some((o) => (o.name || o) === j.work_order)) || (rows.length === 1 ? rows[0] : null);
			return r ? `${j.sales_order} / ${r.idx}` : j.sales_order;
		};
		const so_link = (j) => {
			const label = so_line(j);
			return label ? `<a data-doc="Sales Order" data-name="${esc(j.sales_order)}" data-wo="${esc(j.work_order || "")}">${esc(label)}</a>` : `<span class="faint">${__("No sales order")}</span>`;
		};
		const queue = w.queue.length ? w.queue.map((q) => `<div class="somt-qcard">
				<div class="qh">${so_link(q)}</div>
				<div>${esc(q.item_name || q.item || "")} · ${esc(q.operation)}</div>
				<div class="somt-small">${t(q.expected_start)} → ${t(q.expected_end)}${q.hours != null ? ` · ${fnum(q.hours)} h` : ""}</div></div>`).join("")
			: `<div class="somt-small faint">${__("No queued operations.")}</div>`;
		this.open_drawer(`<div class="somt-deyebrow">${__("Machine")}</div>${esc(w.name)}${w.type ? " · " + esc(w.type) : ""}`, "", `
			<div class="somt-mgrid">
				${box(__("Machine"), esc(w.name))}
				${box(__("Status"), esc(w.activity))}
				${box(__("Operator"), esc(w.operator || "—"))}
				${box(__("Active order"), a && a.sales_order ? so_link(a) : "—")}
				${box(__("Active product"), esc(a ? a.item_name || a.item : "—"))}
				${box(__("Shift output"), `${fnum(w.good_qty)}/${w.target_qty == null ? "—" : fnum(Math.round(w.target_qty))}`)}
				${box(__("Signal rate"), rate)}
				${box(__("Last update"), esc((w.last_update || "—").slice(11, 19) || "—"))}
				${box(__("Utilisation"), (w.utilisation || 0) + "%")}
				${box(__("Downtime today"), (w.downtime_minutes || 0) + " " + __("min"))}
			</div>
			${a ? `<div class="somt-dsec">${__("Active job")}</div><div class="somt-qcard act">
				<div class="qh">${so_link(a)}</div>
				<div>${esc(a.item_name || a.item || "")} · ${esc(a.operation)} · ${__("ERP posted")} ${fnum(a.posted)}/${fnum(a.for_qty)}</div></div>` : ""}
			${w.note ? `<div class="somt-note" style="margin-top:10px">${esc(w.note)}</div>` : ""}
			<div class="somt-dsec">${__("Scheduled operation queue")} (${w.queue.length})</div>
			${queue}
`);
	}

	alert_action(key, action) {
		const go = (remarks) => frappe.call({ method: `${SOMT_API}.update_alert`, args: { alert_key: key, action, remarks } })
			.then(() => this.load_floor(true));
		if (action === "resolve") {
			frappe.prompt({ fieldname: "remarks", fieldtype: "Small Text", label: __("Resolution remarks (optional)") }, (v) => go(v.remarks), __("Resolve alert"), __("Resolve"));
		} else {
			go();
		}
	}

	// ---------------------------------------------------------------- drawers
	open_drawer(title, sub, html) {
		this.$drawer.find(".t").html(title);
		this.$drawer.find(".st").html(sub || "");
		this.$drawer.find(".db").html(html);
		this.$drawer.addClass("open");
		this.$root.find(".somt-drawer-bg").addClass("open");
	}
	close_drawer() {
		this.state.ws_open = null;
		this.$drawer.removeClass("open");
		this.$root.find(".somt-drawer-bg").removeClass("open");
	}

	open_doc(doctype, name) {
		this.open_drawer(esc(name), esc(doctype), `<div class="somt-loading">${__("Loading…")}</div>`);
		frappe.call({ method: `${SOMT_API}.get_doc_summary`, args: { doctype, name } }).then((r) => {
			const d = r.message;
			const status = d.docstatus === 2 ? "Cancelled" : d.status || (d.docstatus === 1 ? "Submitted" : "Draft");
			const fields = d.fields.map((f) => `<span class="k">${esc(f.label)}</span><span>${f.type === "Date" ? fdate(f.value, true) : esc(typeof f.value === "number" ? fnum(f.value) : f.value)}</span>`).join("");
			const items = d.table && d.items.length ? `<h5 style="margin:16px 0 8px;font-size:12px;color:var(--somt-muted)">${esc(d.table.label)} (${d.items.length})</h5>
				<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr>${d.table.columns.map((c) => `<th>${esc(frappe.unscrub(c))}</th>`).join("")}</tr></thead><tbody>
				${d.items.map((it) => `<tr>${d.table.columns.map((c) => `<td>${c.endsWith("date") ? fdate(it[c], true) : esc(typeof it[c] === "number" ? fnum(it[c]) : it[c] || "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : "";
			this.open_drawer(esc(d.name), `${esc(d.doctype)} · ${pill(status, status === "Cancelled" ? "red" : "")}`,
				`<div class="somt-kv">${fields}</div>${items}`);
		}).catch(() => this.open_drawer(esc(name), esc(doctype), `<div class="somt-empty">${__("You may not have permission to view this document.")}</div>`));
	}

	order_of_mwo(mwo) {
		return this.data.rows.find((x) => x.mwos.some((w) => w.name === mwo));
	}

	material_head(m) {
		return `<div class="somt-kv" style="margin-bottom:12px">
			<span class="k">${__("This order needs")}</span><span>${fnum(m.required)} ${esc(m.uom || "")}</span>
			<span class="k">${__("Actual stock")}</span><span>${fnum(m.actual_stock)}</span>
			<span class="k">${__("Reserved · this order")}</span><span>${fnum(m.reserved_own)}</span>
			<span class="k">${__("Reserved · other orders")}</span><span>${fnum(m.reserved_others)}</span>
			<span class="k">${__("Allocated to earlier (simulated)")}</span><span>${fnum(m.earlier_alloc)} ${__("stock")} · ${fnum(m.earlier_incoming)} ${__("incoming")}</span>
			<span class="k">${__("Usable · this order")}</span><span>${fnum(m.usable)}</span>
			<span class="k">${__("Shortage")}</span><span style="color:var(--somt-red)">${fnum(m.shortage)}</span></div>`;
	}

	show_reserved_others(r, m) {
		const rows = m.reserved_others_list.map((o) => {
			if (o.type === "Stock Reservation Entry") {
				return `<tr><td>${docChip(o.voucher_type, o.voucher_no, o.voucher_type)}</td><td class="somt-small">${__("ERPNext reservation")}</td>
					<td class="r">${fnum(o.reserved)}</td><td class="r">${fnum(o.consumed)}</td><td class="r">${fnum(o.outstanding)}</td><td>${pill(o.status, "")}<div>${docChip("Stock Reservation Entry", o.reservation, "SRE")}</div></td></tr>`;
			}
			const other = this.order_of_mwo(o.mwo);
			return `<tr><td>${docChip("Marketing WorkOrder", o.mwo, "MWO")}${other && other.pwos[0] ? "<br>" + docChip("Production WorkOrder", other.pwos[0].name, "PWO") : ""}</td>
				<td>${other ? docChip("Sales Order", other.sales_order, "SO") + `<div class="somt-small">${esc(other.customer_name)}<br>${__("ordered")} ${fdate(other.order_date, true)} · ${__("due")} ${fdate(other.committed, true)} · ${__("priority")} #${other.priority_rank}</div>` : `<span class="faint">${__("not an open order")}</span>`}</td>
				<td class="r">${fnum(o.reserved)}</td><td class="r">${fnum(o.consumed)}</td><td class="r">${fnum(Math.max(o.reserved - o.consumed, 0))}</td><td>${pill(o.status, "")}<div>${docChip("Stock Reservation", o.reservation, "SR")}</div></td></tr>`;
		}).join("") || `<tr><td colspan="6" class="somt-small">${__("No other reservation.")}</td></tr>`;
		this.open_drawer(esc(m.item_code), __("Reserved for other orders — real reservations"), this.material_head(m) + `
			<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>${__("Work order")}</th><th>${__("Sales order")}</th><th class="r">${__("Reserved")}</th><th class="r">${__("Consumed")}</th><th class="r">${__("Outstanding")}</th><th>${__("Status")}</th></tr></thead><tbody>${rows}</tbody></table></div>

`);
	}

	show_earlier(r, m) {
		const rows = m.earlier.map((e) => `<tr><td>#${e.rank}</td><td>${docChip("Sales Order", e.sales_order, "SO")}<div class="somt-small">${esc(e.customer)}</div></td><td>${fdate(e.order_date, true)}</td><td>${fdate(e.committed, true)}</td><td>${docChip("Marketing WorkOrder", e.mwo, "MWO")}</td><td class="r">${fnum(e.stock)}</td><td class="r">${fnum(e.incoming)}</td></tr>`).join("")
			|| `<tr><td colspan="7" class="somt-small">${__("No earlier order took this material.")}</td></tr>`;
		this.open_drawer(esc(m.item_code), `${pill(__("Simulated planning allocation"), "purple")}`, this.material_head(m) + `
			<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>${__("Priority")}</th><th>${__("Earlier order")}</th><th>${__("SO date")}</th><th>${__("Committed")}</th><th>${__("Work order")}</th><th class="r">${__("From stock")}</th><th class="r">${__("From incoming")}</th></tr></thead><tbody>${rows}</tbody></table></div>
`);
	}

	show_stock(r, m) {
		const rows = m.warehouses.map((w) => `<tr><td>${esc(w.warehouse)}</td><td class="r">${fnum(w.qty)}</td></tr>`).join("") || `<tr><td colspan="2" class="somt-small">${__("No stock in any warehouse.")}</td></tr>`;
		this.open_drawer(esc(m.item_code), __("Stock by warehouse"), this.material_head(m) + `
			<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>${__("Warehouse")}</th><th class="r">${__("Actual qty")}</th></tr></thead><tbody>${rows}</tbody></table></div>
			<div class="somt-small" style="margin-top:8px">${__("Free pool for allocation")}: ${fnum(m.unallocated)}.</div>`);
	}

	show_incoming(r, m) {
		const rows = m.incoming.map((x) => `<tr><td>${docChip(x.doctype || "Purchase Order", x.po, x.doctype === "Subcontracting Order" ? "SCO" : "PO")}</td><td>${esc(x.supplier || "—")}</td><td>${fdate(x.po_date, true)}</td><td>${fdate(x.due, true)}</td><td class="r">${fnum(x.qty)}</td><td>${x.owned ? pill(__("Linked to this order / plan"), "green") : pill(__("General supply, shared by priority"), "purple")}</td></tr>`).join("");
		this.open_drawer(esc(m.item_code), __("Incoming purchase quantity allocated to this order"), this.material_head(m) + `
			<div class="somt-mini-wrap"><table class="somt-mini"><thead><tr><th>PO</th><th>${__("Supplier")}</th><th>${__("PO date")}</th><th>${__("Due")}</th><th class="r">${__("Qty")}</th><th>${__("Basis")}</th></tr></thead><tbody>${rows}</tbody></table></div>`);
	}

	show_operation(r, i) {
		const o = r.operations[i];
		if (!o) return;
		const kv = (k, v) => `<span class="k">${k}</span><span>${v}</span>`;
		const cards = o.job_cards.map((j) => `<div class="somt-jc">
			<div class="jh">${docChip("Job Card", j.name, "")} ${pill(j.status, OP_COLOR[j.status] || "")}${j.corrective ? " " + pill(__("Corrective"), "orange") : ""}${j.draft ? "" : " " + pill(__("Submitted"), "green")}${j.running ? " " + pill(__("Time log running"), "blue") : ""}${j.qi_pending ? " " + pill(__("Inspection pending"), "orange") : ""}</div>
			<div class="somt-small">${__("Qty")} ${fnum(j.completed)} / ${fnum(j.for_qty)}${j.loss ? " · " + __("loss") + " " + fnum(j.loss) : ""}${j.batch ? " · " + __("batch") + " " + esc(j.batch) : ""} · ${fnum(j.mins)} ${__("min logged")} · ${__("expected")} ${fdate(j.expected_start)} → ${fdate(j.expected_end)}</div>
			${j.logs.length ? `<table class="somt-mini" style="margin-top:6px"><thead><tr><th>${__("From")}</th><th>${__("To")}</th><th class="r">${__("Min")}</th><th class="r">${__("Qty")}</th><th>${__("Employee")}</th></tr></thead><tbody>
				${j.logs.map((l) => `<tr><td>${esc((l.from || "").slice(0, 16))}</td><td>${l.to ? esc(l.to.slice(0, 16)) : `<b>${__("running")}</b>`}</td><td class="r">${fnum(l.mins)}</td><td class="r">${fnum(l.qty)}</td><td>${esc(l.employee || "—")}</td></tr>`).join("")}</tbody></table>` : `<div class="somt-small faint">${__("No time logs yet")}</div>`}
		</div>`).join("");
		this.open_drawer(esc(o.operation), `${esc(r.sales_order)} · ${o.work_order ? docChip("Work Order", o.work_order, "WO") : esc(o.source)}`, `
			<div class="somt-kv">${kv(__("Sequence"), esc(o.sequence) + (o.parallel ? " · " + __("parallel") : ""))}${kv(__("Workstation"), `${esc(o.workstation || "—")} ${o.workstation_type ? `<span class="somt-small">(${esc(o.workstation_type)})</span>` : ""}`)}
			${kv(__("Planned / completed / pending"), `${fnum(o.planned_qty)} / ${fnum(o.completed_qty)} / ${fnum(o.pending_qty)}`)}${kv(__("Processing (derived)"), fnum(o.processing_qty))}${kv(__("Scrap / process loss"), fnum(o.scrap_qty))}
			${kv(__("Planned / actual / remaining min"), `${fnum(o.time_in_mins)} / ${fnum(o.actual_mins)} / ${fnum(o.remaining_mins)}`)}
			${kv(__("Planned"), `${esc(o.planned_start || "—")} → ${esc(o.planned_end || "—")}`)}${kv(__("Actual"), `${esc(o.actual_start || "—")} → ${esc(o.actual_end || "—")}`)}
			${kv(__("Expected (schedule)"), o.expected_end ? `${fdate(o.expected_start, true)} → ${fdate(o.expected_end, true)} ${est()}` : "—")}
			${kv(__("Employees"), esc(o.employees.join(", ") || "—"))}${kv(__("Status"), pill(o.status, OP_COLOR[o.status] || ""))}</div>
			<h5 style="margin:16px 0 8px;font-size:12px;color:var(--somt-muted)">${__("Job Cards")} (${o.job_cards.length})</h5>
			${cards || `<span class="faint">${o.source === "Work Order" ? __("None yet") : __("Planned operation — Job Cards are created with the Work Order.")}</span>`}`);
	}

	show_stage(id, i) {
		const r = this.row(id);
		const s = r.stages[i];
		if (s.op_row) return this.show_operation(r, r.operations.findIndex((o) => o.row_id === s.op_row));
		const docs = s.docs.length ? s.docs.map(([dt, n]) => docChip(dt, n, dt)).join("") : `<span class="faint">${__("No document yet")}</span>`;
		this.open_drawer(esc(s.label), `${esc(r.sales_order)} · ${esc(r.item_code)}`,
			`<div class="somt-kv"><span class="k">${__("Done")}</span><span>${fnum(s.done)} / ${fnum(s.total)} (${s.pct}%)</span><span class="k">${__("State")}</span><span>${pill(s.state === "done" ? "Done" : s.state === "active" ? "In progress" : "Waiting", s.state === "done" ? "green" : s.state === "active" ? "orange" : "")}</span></div>
			<div class="somt-docs" style="margin-top:12px">${docs}</div>`);
	}

	show_timeline_stage(r, i) {
		const p = this.timeline_points(r)[i];
		const s = this.data.settings;
		const short = r.materials.filter((m) => m.shortage > 0).sort((a, b) => (a.ready_date < b.ready_date ? 1 : -1));
		const pos = [...new Set(r.materials.flatMap((m) => [m.purchase_order, ...m.incoming.map((x) => x.po)]).filter(Boolean))];
		const wd = (n) => `${n} ${__("working day(s)")}`;
		// each stage: [rows of [label, value], linked documents]
		const notes = {
			order: [[[__("Basis"), __("Sales Order date")]], [["Sales Order", r.sales_order]]],
			procure: [[[__("Purchase orders"), pos.length ? `${pos.length}` : __("None yet")]], pos.map((p) => ["Purchase Order", p])],
			material: [short.length
				? [[__("Last material"), esc(short[0].item_code)], [__("Short qty"), `${fnum(short[0].shortage)} ${esc(short[0].uom || "")}`], [__("Basis"), esc(short[0].ready_basis)]]
				: [[__("Material"), __("All covered")]], r.plans.map((p) => ["Manufacturing Plan", p.name])],
			queue: [[[__("Workstations"), r.schedule_basis === "workstations" ? esc(r.workstations_used.join(", ")) : __("Assumed lines")], [__("Earlier commitments"), `${r.ahead.length}`]], r.pwos.map((p) => ["Production WorkOrder", p.name])],
			mfg: [[[__("Remaining work"), `${fnum(r.remaining_minutes)} ${__("min")}`], [__("Working days"), `${r.mfg_days_used || "—"}`]], r.work_orders.map((w) => ["Work Order", w.name])],
			qc: [[[__("Final inspection"), wd(s.qc_days)]], r.quality.filter((q) => q.level === "Final").map((q) => ["TS Quality Checking", q.name])],
			pack: [[[__("Packing"), wd(s.packing_days)]], []],
			dispatch: [[[__("Dispatch preparation"), wd(s.dispatch_days)]], r.delivery_notes.map((d) => ["Delivery Note", d])],
			delivery: [[[__("Transport"), s.transport_days ? wd(s.transport_days) : __("Not set")]], r.delivery_notes.map((d) => ["Delivery Note", d])],
			commit: [[[__("Basis"), __("Promised on the Sales Order line")]], [["Sales Order", r.sales_order]]],
		}[p.key];
		this.open_drawer(esc(p.label), `${esc(r.sales_order)} · ${esc(r.item_code)}`, `
			<div class="somt-kv"><span class="k">${__("Date")}</span><span><b>${fdate(p.date, true)}</b></span>
			<span class="k">${__("State")}</span><span>${p.done ? pill(__("Done"), "green") : p.commit ? pill(__("Commitment"), "blue") : p.date ? pill(__("Estimated"), "purple") : pill(__("Not available"), "")}</span>
			${p.dur != null ? `<span class="k">${__("Duration")}</span><span>${p.dur} ${__("days from previous stage")}</span>` : ""}
			${p.driver ? `<span class="k">${__("Critical")}</span><span>${pill(__("Drives the delivery date"), "red")}</span>` : ""}
			${notes[0].map(([k, v]) => `<span class="k">${k}</span><span>${v}</span>`).join("")}</div>
			${notes[1].length ? `<div class="somt-docs" style="margin-top:12px">${notes[1].map(([dt, n]) => docChip(dt, n, dt)).join("")}</div>` : ""}`);
	}

	// ---------------------------------------------------------------- dialogs
	show_assumptions() {
		const s = this.data ? this.data.settings : this.settings;
		const f = (fieldname, label) => ({ fieldname, fieldtype: "Int", label, default: s[fieldname] });
		const d = new frappe.ui.Dialog({
			title: __("Planning assumptions"),
			fields: [
				{ fieldtype: "HTML", options: `<p class="text-muted small">${__("Used only where the site has no real value (no PO due date, no item lead time, no BOM operations, no transport time). Nothing is saved to ERPNext; values are kept in this browser.")}</p>` },
				{ fieldtype: "Section Break", label: __("Material") },
				f("purchase_lead_days", __("Bought-out lead time (days)")), f("casting_lead_days", __("Casting lead time (days)")), f("subcontract_lead_days", __("Subcontract lead time (days)")),
				{ fieldtype: "Column Break" },
				f("request_processing_days", __("Requisition → PO (days)")), f("overdue_po_buffer_days", __("Extra wait for an overdue PO (days)")), f("transfer_days", __("QC / transfer after receipt (days)")),
				{ fieldtype: "Section Break", label: __("Production") },
				f("mfg_days", __("Manufacturing time per order line (working days)")), f("parallel_jobs", __("Order lines in production at once")),
				{ fieldtype: "Column Break" },
				f("at_risk_days", __("'At risk' margin (days)")),
				{ fieldtype: "Section Break", label: __("After production (working days)") },
				f("qc_days", __("Final inspection")), f("packing_days", __("Packing")),
				{ fieldtype: "Column Break" },
				f("dispatch_days", __("Dispatch preparation")), f("transport_days", __("Transport to customer (0 = unknown)")),
			],
			primary_action_label: __("Apply"),
			primary_action: (v) => {
				this.settings = Object.assign({}, this.settings, v);
				localStorage.setItem("somt_settings", JSON.stringify(this.settings));
				d.hide();
				this.refresh();
			},
			secondary_action_label: __("Restore defaults"),
			secondary_action: () => {
				this.settings = { priority: this.settings.priority };
				localStorage.setItem("somt_settings", JSON.stringify(this.settings));
				d.hide();
				this.refresh();
			},
		});
		d.show();
	}

	export(kind) {
		if (!this.data) return;
		const rows = this.filtered();
		const header = ["Priority", "Sales Order", "Line", "Order Date", "Customer", "Item", "Item Name", "Qty", "UOM", "BOM", "Marketing WO", "Production WO", "Plan", "Current Stage", "Material Readiness %", "Lines Ready", "Lines Total", "Can Make Now", "Procurement", "Produced", "Delivered", "Progress %", "Committed", "Material Ready", "Production Start", "First Batch Qty", "First Batch Done", "Production Done", "Dispatch Ready", "Expected Delivery", "Variance Days", "Confidence", "Status", "Delivery Risk", "Bottleneck", "Responsible", "Action", "Material State", "Operation Status", "BOM Source", "Production Plans", "Work Orders", "Schedule Basis", "FG Reserved", "Pending Delivery"];
		const lines = rows.map((r) => [r.priority_rank, r.sales_order, r.idx, r.order_date, r.customer_name, r.item_code, r.item_name, r.qty, r.uom, r.bom, r.mwos.map((m) => m.name).join(" "), r.pwos.map((p) => p.name).join(" "), r.plans.map((p) => p.name).join(" "), r.current_stage, r.has_plan ? r.readiness : "", r.ready_lines, r.total_lines, r.makeable, r.procurement, r.produced, r.delivered, r.progress, r.committed, r.material_ready, r.prod_start, r.first_batch ? r.first_batch.qty : "", r.first_batch ? r.first_batch.end : "", r.prod_end, r.dispatch_date, r.expected_delivery, r.variance, r.confidence, r.status, r.risk, r.action.bottleneck, r.action.dept, r.action.text, r.material_state, r.operation_status, r.bom_source, r.production_plans.join(" "), r.work_orders.map((w) => w.name).join(" "), r.schedule_basis, r.fg_reserved, r.pending_delivery]);
		let blob, ext;
		if (kind === "xls") {
			const cellx = (v) => `<td>${esc(v == null ? "" : v)}</td>`;
			const html = `<html><head><meta charset="utf-8"></head><body><table border="1"><tr>${header.map((h) => `<th>${esc(h)}</th>`).join("")}</tr>${lines.map((l) => `<tr>${l.map(cellx).join("")}</tr>`).join("")}</table></body></html>`;
			blob = new Blob(["﻿" + html], { type: "application/vnd.ms-excel" });
			ext = "xls";
		} else {
			const csv = [header, ...lines].map((l) => l.map((v) => `"${String(v == null ? "" : v).replace(/"/g, '""')}"`).join(",")).join("\n");
			blob = new Blob(["﻿" + csv], { type: "text/csv;charset=utf-8" });
			ext = "csv";
		}
		const a = document.createElement("a");
		a.href = URL.createObjectURL(blob);
		a.download = `sales_order_manufacturing_tracker_${this.data.today}.${ext}`;
		a.click();
		setTimeout(() => URL.revokeObjectURL(a.href), 1000);
	}
}
