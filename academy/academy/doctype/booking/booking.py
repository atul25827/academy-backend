# Copyright (c) 2026, Meril and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

EVENTPORTAL_STATUS_ENDPOINT = "/api/method/event_portal.event_management_system.api.academy.update_academy_status"


class Booking(Document):
	def validate(self):
		self.set_event_dates()
		self.set_is_external()

	def on_update(self):
		# Fires on insert and on every save; only push when event_status actually changed.
		if self.has_value_changed("event_status"):
			self.sync_event_status_to_eventportal()

	def set_event_dates(self):
		if self.get("event_planning"):
			dates = [row.event_date for row in self.get("event_planning") if row.event_date and not int(row.get("is_deleted") or 0)]
			if dates:
				self.event_start_date = min(dates)
				self.event_end_date = max(dates)
			else:
				self.event_start_date = None
				self.event_end_date = None
		else:
			self.event_start_date = None
			self.event_end_date = None

	def set_is_external(self):
		has_external = False
		if self.get("event_planning"):
			for row in self.get("event_planning"):
				if not int(row.get("is_deleted") or 0):
					if row.get("booking_type") and "External" in row.booking_type:
						has_external = True
						break
		self.is_external = 1 if has_external else 0

	# ------------------------------------------------------------------
	# Event Portal status sync
	# ------------------------------------------------------------------
	def sync_event_status_to_eventportal(self):
		if frappe.flags.in_import or frappe.flags.in_install or frappe.flags.in_migrate:
			return
		if not self.event_status:
			return

		payload = {
			"booking_id": self.booking_id or self.name,
			"status": self.event_status,
			"remarks": self.get_status_remark(),
		}

		# Resolve URL now (inside the request) — background workers have no request host.
		base_url = frappe.conf.get("eventportal_base_url") or frappe.utils.get_url()

		# Send only after the DB commit succeeds, outside the request cycle.
		frappe.enqueue(
			"academy.academy.doctype.booking.booking.push_event_status_to_eventportal",
			queue="short",
			enqueue_after_commit=True,
			url=base_url.rstrip("/") + EVENTPORTAL_STATUS_ENDPOINT,
			payload=payload,
		)

	def get_status_remark(self):
		"""Remark tied to the current status change: the cancel comment for a
		cancel request, otherwise the remark of the approver row that just acted."""
		if self.event_status == "Cancel Request":
			return self.cancel_comment or ""

		before = self.get_doc_before_save()
		for table in ("cancel_approver", "approver"):
			prev_rows = {r.name: r for r in (before.get(table) or [])} if before else {}
			for row in reversed(self.get(table) or []):
				if row.approver_status not in ("Approved", "Rejected"):
					continue
				prev = prev_rows.get(row.name)
				if not prev or prev.approver_status != row.approver_status:
					return row.remark or ""
		return ""


def push_event_status_to_eventportal(url, payload):
	import requests

	headers = {"Content-Type": "application/json", "Accept": "application/json"}
	api_key = frappe.conf.get("eventportal_api_key")
	api_secret = frappe.conf.get("eventportal_api_secret")
	if api_key and api_secret:
		headers["Authorization"] = f"token {api_key}:{api_secret}"

	try:
		response = requests.post(url, json=payload, headers=headers, timeout=20)
		response.raise_for_status()
	except Exception:
		frappe.log_error(
			title=f"Event Portal status sync failed: {payload.get('booking_id')}",
			message=f"URL: {url}\nPayload: {frappe.as_json(payload)}\n\n{frappe.get_traceback()}",
		)
