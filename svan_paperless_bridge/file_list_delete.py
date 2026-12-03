# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Deleting files selected in the File list. Frappe's delete_bulk deletes them one after
another with a commit each and locks each without waiting (delete_doc, wait=False). Every
deletion fires the webhook (archive mark) and, after its commit, the tag reconciliation;
both lock the files of the business document for a moment, so the next file failed with
"being modified by another user". Here each file waits for those jobs first, as the
removal from the form sidebar does (attachment_removal).
"""

import json
from functools import partial

import frappe
from frappe import _
from frappe.desk.reportview import delete_items as frappe_delete_items
from frappe.utils import escape_html

from svan_paperless_bridge.attachment_removal import (
	check_paperless_reachable,
	delete_waiting,
	readable_reason,
)
from svan_paperless_bridge.business_tags import reconciliations_deferred
from svan_paperless_bridge.file_versions import is_version_file
from svan_paperless_bridge.utils.sync_log import log_sync_event
from svan_paperless_bridge.utils.whitelist import is_whitelisted

# As Frappe: more files are deleted in a background job.
BULK_LIMIT = 10
DELETE_JOB = "svan_paperless_bridge.file_list_delete.delete_files"
PROGRESS_FROM = 5


@frappe.whitelist(methods=["POST", "DELETE"])
def delete_items():
	"""Override of frappe.desk.reportview.delete_items; other DocTypes go to Frappe.
	Returns the names not deleted, or None when a job was enqueued, as Frappe does.
	"""
	if frappe.form_dict.get("doctype") != "File":
		return frappe_delete_items()
	names = sorted(json.loads(frappe.form_dict.get("items")), reverse=True)
	settings = frappe.get_single("SVAN Paperless Settings")
	check_paperless_reachable(_synced(_load(names), settings), settings)
	if len(names) > BULK_LIMIT:
		# Waiting for the jobs takes longer than Frappe's own deletion.
		frappe.enqueue(DELETE_JOB, queue="long", names=names)
		return None
	return delete_files(names)


def delete_files(names):
	"""Versions before their original, each file committed on its own; one that fails is
	left and reported, the others are still deleted. Tags are reconciled at the end.
	"""
	settings = frappe.get_single("SVAN Paperless Settings")
	files = sorted(_load(names), key=is_version_file, reverse=True)
	deleted, failed = [], []
	frappe.flags.in_bulk_delete = True
	with reconciliations_deferred():
		for number, file_doc in enumerate(files, start=1):
			try:
				delete_waiting(file_doc, partial(frappe.delete_doc, "File", file_doc.name))
			except Exception as error:
				failed.append((file_doc, error))
			else:
				deleted.append(file_doc)
			frappe.db.commit()
			_publish_progress(number, len(files), file_doc)
	_report(deleted, failed, settings)
	return [file_doc.name for file_doc, _error in failed]


def _load(names):
	return [frappe.get_doc("File", name) for name in names if frappe.db.exists("File", name)]


def _synced(files, settings):
	return [
		f for f in files if f.svan_paperless_document_id and is_whitelisted(f.attached_to_doctype, settings)
	]


def _publish_progress(number, total, file_doc):
	if total >= PROGRESS_FROM:
		frappe.publish_realtime(
			"progress",
			{
				"progress": [number, total],
				"title": _("Deleting {0}").format(_("File")),
				"description": file_doc.name,
			},
			user=frappe.session.user,
		)


def _report(deleted, failed, settings):
	if not failed:
		frappe.msgprint(
			_("Deleted {0} records from {1} doctype").format(len(deleted), "File"),
			realtime=True,
			title=_("Bulk Operation Successful"),
		)
		return
	log_sync_event(
		failed[0][0].name,
		settings,
		"Warn",
		"file_list_delete.delete_files",
		title=f"Deleting files from the list: {len(failed)} not deleted",
		details=(
			f"Deleted: {', '.join(f.file_name for f in deleted) or '-'}\n"
			"Not deleted:\n"
			+ "\n".join(f"{f.file_name}: {type(error).__name__}: {error}" for f, error in failed)
		),
	)
	frappe.db.commit()
	# Frappe's messages of the failed deletions would repeat the reasons below.
	frappe.clear_messages()
	lines = [_("Not deleted: {0}").format(len(failed))]
	lines += [f"{escape_html(file_doc.file_name)}: {readable_reason(error)}" for file_doc, error in failed]
	if deleted:
		lines.append(_("The other files were deleted."))
	frappe.msgprint("<br>".join(lines), realtime=True, title=_("Bulk Operation Failed"))
