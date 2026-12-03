# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""The user "Paperless NGX", to whom the changes the webhook takes over from Paperless
NGX are attributed, so the history of a business document shows where they came from.
It cannot log in: disabled, no roles, no password, and an address that never
receives mail (so no password reset either).
"""

from contextlib import contextmanager

import frappe

from svan_paperless_bridge.utils.sync_log import log_sync_event

PAPERLESS_USER = "paperless-ngx@svan-paperless-bridge.invalid"
PAPERLESS_USER_NAME = "Paperless NGX"
# Only set when the user is created; an administrator may change it later.
PAPERLESS_USER_LANGUAGE = "de"


def ensure_paperless_user():
	"""Create the user if it is missing; an existing one is left as it is."""
	if frappe.db.exists("User", PAPERLESS_USER):
		return
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": PAPERLESS_USER,
			"first_name": PAPERLESS_USER_NAME,
			"enabled": 0,
			"language": PAPERLESS_USER_LANGUAGE,
			"send_welcome_email": 0,
		}
	)
	user.flags.no_welcome_mail = True
	user.insert(ignore_permissions=True)


@contextmanager
def saving_for_paperless(doc, settings, log_file_name):
	"""Save doc for "Paperless NGX": as the current user, in the language of "Paperless
	NGX", then attribute the save to it. Saving as that user fails: ERPNext checks the
	session user's permissions on linked records (e.g. every Item of a Sales Order) even
	with ignore_permissions. money_in_words() and every translation follow
	frappe.local.lang, which is restored afterwards, also after an error. Without the
	user nothing changes.
	"""
	if not frappe.db.exists("User", PAPERLESS_USER):
		log_sync_event(
			log_file_name,
			settings,
			"Warn",
			"paperless_user.saving_for_paperless",
			title="User 'Paperless NGX' missing - change saved as the current user",
			details=f"Expected user: {PAPERLESS_USER}. Run bench migrate to create it again.",
		)
		yield
		return

	lang = frappe.local.lang
	frappe.local.lang = frappe.db.get_value("User", PAPERLESS_USER, "language") or lang
	try:
		yield
	finally:
		frappe.local.lang = lang
	_attribute_save(doc)


def _attribute_save(doc):
	"""Within the same transaction: the document and the history entry (Version) its
	save just wrote, recognisable as created no earlier than the document's new modified.
	"""
	frappe.db.set_value(doc.doctype, doc.name, "modified_by", PAPERLESS_USER, update_modified=False)
	frappe.db.sql(
		"""
		UPDATE `tabVersion`
		SET owner = %(user)s, modified_by = %(user)s
		WHERE ref_doctype = %(doctype)s AND docname = %(name)s AND creation >= %(modified)s
		""",
		{"user": PAPERLESS_USER, "doctype": doc.doctype, "name": doc.name, "modified": doc.modified},
	)
	frappe.clear_document_cache(doc.doctype, doc.name)
