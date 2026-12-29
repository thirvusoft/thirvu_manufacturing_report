import frappe
from frappe.model.document import Document


class ManufacturingAlert(Document):
	"""User actions (acknowledge / resolve) on a derived shop-floor alert. One record per alert key."""

	def validate(self):
		if self.status == "Acknowledged" and not self.acknowledged_by:
			self.acknowledged_by = frappe.session.user
			self.acknowledged_on = frappe.utils.now_datetime()
		if self.status == "Resolved" and not self.resolved_by:
			self.resolved_by = frappe.session.user
			self.resolved_on = frappe.utils.now_datetime()
