"""Finite-capacity scheduling of remaining operation time, per workstation, per working day.

Rules (documented assumptions where ERPNext has no data):
    * Daily minutes of one machine = Workstation Working Hours (enabled rows). No rows -> 480 min (assumed).
    * Machines = Workstation.production_capacity (default 1). A workstation is never booked beyond
      machines × daily minutes on a day; one operation uses at most one machine-day per day.
    * Non-working days = the workstation's Holiday List, else the company's default Holiday List, else
      Sundays (assumed). Manufacturing Settings "Allow Production on Holidays" disables this.
    * Operations with the same Sequence ID run in parallel; otherwise operations run in order.
    * Existing commitments are booked first: open Work Orders not linked to a tracked order line, then
      order lines in priority order. Already-completed quantities are never booked again.
"""

import math

import frappe
from frappe.utils import add_days, cint, flt, getdate

DEFAULT_DAY_MINUTES = 480
ASSUMED_LANE = "Shop floor (assumed)"
NO_WORKSTATION = "(no workstation)"


def _clock_minutes(t):
	"""Time field value (timedelta from the database, or 'HH:MM[:SS]') -> minutes after midnight."""
	from datetime import timedelta

	if t is None or t == "":
		return None
	if isinstance(t, timedelta):
		return t.total_seconds() / 60
	parts = [int(float(x)) for x in str(t).split(":")[:2]]
	return parts[0] * 60 + (parts[1] if len(parts) > 1 else 0)


def _minutes_between(start, end):
	s, e = _clock_minutes(start), _clock_minutes(end)
	if s is None or e is None:
		return 0
	return e - s if e > s else e + 1440 - s  # a shift crossing midnight


class CapacityPlanner:
	def __init__(self, company_holiday_dates, assumed_machines):
		self.company_holidays = company_holiday_dates
		self.on_holidays = cint(frappe.db.get_single_value("Manufacturing Settings", "allow_production_on_holidays"))
		self.ws = {}
		self.used = {}
		self.assumed_machines = max(cint(assumed_machines), 1)
		self._holiday_lists = {}

	# -------------------------------------------------------------- workstation calendar
	def load(self, names):
		names = [n for n in set(names) if n and n not in self.ws and n not in (ASSUMED_LANE, NO_WORKSTATION)]
		if not names:
			return
		hours = {}
		for h in frappe.get_all("Workstation Working Hour", filters={"parent": ["in", names], "parenttype": "Workstation"}, fields=["parent", "start_time", "end_time", "hours", "enabled"]):
			if h.get("enabled") is not None and not cint(h.enabled):
				continue
			mins = flt(h.hours) * 60 if flt(h.hours) else _minutes_between(h.start_time, h.end_time)
			hours[h.parent] = hours.get(h.parent, 0) + mins
		for w in frappe.get_all("Workstation", filters={"name": ["in", names]}, fields=["name", "production_capacity", "holiday_list", "workstation_type", "status"]):
			self.ws[w.name] = frappe._dict(
				machines=max(cint(w.production_capacity), 1),
				day_minutes=hours.get(w.name) or DEFAULT_DAY_MINUTES,
				hours_assumed=not hours.get(w.name),
				holidays=self._holiday_dates(w.holiday_list) if w.holiday_list else self.company_holidays,
				type=w.workstation_type, status=w.status,
			)

	def _holiday_dates(self, holiday_list):
		if holiday_list not in self._holiday_lists:
			self._holiday_lists[holiday_list] = {getdate(d) for d in frappe.get_all("Holiday", filters={"parent": holiday_list}, pluck="holiday_date")}
		return self._holiday_lists[holiday_list]

	def lane(self, name):
		if name in self.ws:
			return self.ws[name]
		if name == ASSUMED_LANE:
			return frappe._dict(machines=self.assumed_machines, day_minutes=DEFAULT_DAY_MINUTES, hours_assumed=True, holidays=self.company_holidays)
		return frappe._dict(machines=1, day_minutes=DEFAULT_DAY_MINUTES, hours_assumed=True, holidays=self.company_holidays)

	def working(self, lane, day):
		if self.on_holidays:
			return True
		if lane.holidays:
			return day not in lane.holidays
		return day.weekday() != 6

	# -------------------------------------------------------------- booking
	def book(self, workstation, earliest, minutes):
		"""Book `minutes` on the workstation from `earliest`. Returns (start_day, end_day)."""
		lane = self.lane(workstation or NO_WORKSTATION)
		key = workstation or NO_WORKSTATION
		day = getdate(earliest)
		remaining = flt(minutes)
		start = None
		if remaining <= 1e-6:
			while not self.working(lane, day):
				day = add_days(day, 1)
			return day, day
		for _ in range(1500):
			if self.working(lane, day):
				free = lane.machines * lane.day_minutes - self.used.get((key, day), 0)
				take = min(remaining, lane.day_minutes, free)
				if take > 1e-6:
					start = start or day
					self.used[(key, day)] = self.used.get((key, day), 0) + take
					remaining -= take
					if remaining <= 1e-6:
						return start, day
			day = add_days(day, 1)
		return start or getdate(earliest), day

	def schedule_operations(self, ops, earliest):
		"""ops: operation dicts (remaining_mins, workstation, sequence, has_sequence). Sets op['sched_start'/'sched_end'].
		Returns (start, end) of the whole set, or (None, None) when there is nothing left to do."""
		todo = [o for o in ops if flt(o.get("remaining_mins")) > 0]
		if not todo:
			return None, None
		groups = []
		for o in sorted(todo, key=lambda o: (flt(o["sequence"]), o.get("row_id") or "")):
			if groups and o["has_sequence"] and groups[-1][0] == ("seq", o["sequence"]):
				groups[-1][1].append(o)
			else:
				groups.append((("seq", o["sequence"]) if o["has_sequence"] else ("row", o.get("row_id")), [o]))
		start_all, at = None, getdate(earliest)
		end_all = at
		for _, group in groups:
			group_end = at
			for o in group:
				s, e = self.book(o.get("workstation"), at, o["remaining_mins"])
				o["sched_start"], o["sched_end"] = str(s), str(e)
				start_all = min(start_all, s) if start_all else s
				group_end = max(group_end, e)
			at = group_end
			end_all = group_end
		return start_all, end_all

	def first_free_day(self, workstations, earliest):
		"""Earliest day any of the workstations has free capacity (for display)."""
		best = None
		for w in workstations or [NO_WORKSTATION]:
			lane = self.lane(w)
			day = getdate(earliest)
			for _ in range(1500):
				if self.working(lane, day) and self.used.get((w, day), 0) < lane.machines * lane.day_minutes - 1e-6:
					break
				day = add_days(day, 1)
			best = day if best is None or day < best else best
		return best

	def utilisation(self, workstation, day):
		lane = self.lane(workstation)
		cap = lane.machines * lane.day_minutes
		return round(self.used.get((workstation, getdate(day)), 0) / cap * 100) if cap else 0


def assumed_operation(pending_qty, qty, mfg_days):
	"""Line without operations anywhere (no Work Order, no BOM operations): one assumed operation of
	`mfg_days` working days for the full quantity, pro-rated for what is already produced."""
	if not qty or pending_qty <= 0:
		return []
	minutes = DEFAULT_DAY_MINUTES * flt(mfg_days) * flt(pending_qty) / flt(qty)
	return [{
		"source": "Assumption", "work_order": None, "row_id": "assumed", "operation": "Manufacturing (assumed)",
		"sequence": 1, "has_sequence": False, "workstation": ASSUMED_LANE, "remaining_mins": round(minutes, 1),
		"parallel": False,
	}]


def days_ceil(minutes, day_minutes=DEFAULT_DAY_MINUTES):
	return math.ceil(flt(minutes) / day_minutes) if minutes else 0
