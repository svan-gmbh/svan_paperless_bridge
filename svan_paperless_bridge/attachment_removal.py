# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Frappe's attachment sidebar removes all attachments of one name at once, in
parallel requests: their deletions lock each other's rows in Paperless NGX's on_trash
("Deadlock"), and the question about an original came after its versions were gone.
For whitelisted DocTypes the client (public/js/attachment_removal.js) checks first,
asks if needed, then hands the whole removal to ONE request, which runs to its end
even if the user closes the window.
"""

from functools import partial

import frappe
import requests
from frappe import _
from frappe.utils import escape_html

from svan_paperless_bridge.business_tags import reconcile_after_commit, reconciliations_deferred
from svan_paperless_bridge.file_versions import is_version_file, lock_attachments
from svan_paperless_bridge.name_sync import lock_files
from svan_paperless_bridge.original_question import other_files_of_document, question, versions_only
from svan_paperless_bridge.paperless_delete import (
	KEEP_ORIGINAL_FLAG,
	check_original_permission,
	delete_keeping_paperless_original,
)
from svan_paperless_bridge.utils.conflict_retry import CONFLICTS, MAX_ATTEMPTS, undo_attempt
from svan_paperless_bridge.utils.sync_log import log_sync_event
from svan_paperless_bridge.utils.whitelist import is_whitelisted, whitelisted_doctypes

SAVEPOINT = "svan_paperless_attachment_removal"


def extend_bootinfo(bootinfo):
	"""The client takes over removals of these DocTypes only. Read on every page load,
	not cached with the boot session, so a changed whitelist applies after a reload.
	"""
	settings = frappe.get_single("SVAN Paperless Settings")
	bootinfo.svan_paperless_doctypes = sorted(whitelisted_doctypes(settings))


@frappe.whitelist(methods=["POST"])
def check_removal(doctype, docname, file_names):
	"""The question to ask before the removal, if any. Deletes nothing."""
	removal = Removal(doctype, docname, frappe.parse_json(file_names))
	kept = removal.originals_to_keep()
	return {
		"keep_originals": [original.name for original, _versions in kept],
		"message": "<br><br>".join(question(original, versions) for original, versions in kept) or None,
	}


@frappe.whitelist(methods=["POST"])
def remove_attachments(doctype, docname, file_names, keep_originals):
	"""Delete the files one after another after the user confirmed; keep_originals are
	the originals the user agreed to keep in Paperless NGX. Checks everything again.
	"""
	removal = Removal(doctype, docname, frappe.parse_json(file_names))
	confirmed = set(frappe.parse_json(keep_originals) or [])
	if confirmed != {original.name for original, _versions in removal.originals_to_keep()}:
		frappe.throw(
			_("The attachments have changed in the meantime. Nothing was deleted. Please try again.")
		)
	removal.delete(confirmed)


class Removal:
	"""All attachments of one name on one business document, checked before anything is deleted."""

	def __init__(self, doctype, docname, file_names):
		self.settings = frappe.get_single("SVAN Paperless Settings")
		self.doctype = doctype
		self.docname = docname
		frappe.has_permission(doctype, "write", docname, throw=True)
		self.files = [self._load(name) for name in file_names]
		if not self.files or len({f.file_name for f in self.files}) != 1:
			self._reject()
		self._check_paperless_reachable()

	def originals_to_keep(self):
		"""(original, versions) for each original whose document keeps versions held by
		files outside this removal: Paperless NGX can only keep it, after asking.
		"""
		if self.settings.archive_deleted_files or not self._synced():
			return []
		removed = [f.name for f in self.files]
		kept = []
		for file_doc in self._synced():
			if is_version_file(file_doc):
				continue
			versions = versions_only(other_files_of_document(file_doc, removed))
			if versions:
				check_original_permission(file_doc, self.settings)
				kept.append((file_doc, versions))
		return kept

	def delete(self, keep_originals):
		"""Versions first: the original's deletion decides about the whole document.
		Each file is committed on its own; a failure stops the rest and is reported.
		"""
		deleted = []
		with reconciliations_deferred():
			reconcile_after_commit(self.doctype, self.docname)
			for file_doc in sorted(self.files, key=is_version_file, reverse=True):
				self._delete_file(file_doc, file_doc.name in keep_originals, deleted)
				deleted.append(file_doc)

	def _delete_file(self, file_doc, keep_original, deleted):
		if keep_original:
			delete = partial(delete_keeping_paperless_original, file_doc.name)
		else:
			delete = partial(frappe.delete_doc, "File", file_doc.name)
		try:
			delete_waiting(file_doc, delete)
		except Exception as error:
			self._stop(deleted, file_doc, error)
		frappe.db.commit()

	def _load(self, name):
		file_doc = frappe.get_doc("File", name) if frappe.db.exists("File", name) else None
		if not file_doc or (file_doc.attached_to_doctype, file_doc.attached_to_name) != (
			self.doctype,
			self.docname,
		):
			self._reject()
		frappe.has_permission("File", "delete", doc=file_doc, throw=True)
		return file_doc

	def _reject(self):
		frappe.throw(_("These attachments cannot be removed together. Nothing was deleted."))

	def _synced(self):
		if not is_whitelisted(self.doctype, self.settings):
			return []
		return [f for f in self.files if f.svan_paperless_document_id]

	def _check_paperless_reachable(self):
		check_paperless_reachable(self._synced(), self.settings)

	def _stop(self, deleted, failed, error):
		remaining = [f for f in self.files if f not in deleted]
		frappe.clear_last_message()
		frappe.local.response.pop(KEEP_ORIGINAL_FLAG, None)
		log_sync_event(
			failed.name,
			self.settings,
			"Warn",
			"attachment_removal.remove_attachments",
			title="Removal of attachments stopped",
			details=(
				f"Deleted: {', '.join(_label(f) for f in deleted) or '-'}\n"
				f"Not deleted: {', '.join(_label(f) for f in remaining)}\n\n{type(error).__name__}: {error}"
			),
		)
		frappe.db.commit()
		frappe.throw(
			_("Deleted: {0}. Not deleted: {1}. Reason: {2} Please delete the rest again later.").format(
				", ".join(_label(f, translate=True) for f in deleted) or _("nothing"),
				", ".join(_label(f, translate=True) for f in remaining),
				readable_reason(error),
			),
			title=_("Removal Stopped"),
		)


def delete_waiting(file_doc, delete):
	"""delete() the file after waiting for the jobs the deletion of its neighbours
	started, again after a conflict, at most MAX_ATTEMPTS times. A failed attempt is
	undone; the last error is raised. Another attempt is safe: Paperless NGX answers 404
	for what is gone already (a success), and the rollback has taken an archive mark back.
	"""
	for attempt in range(1, MAX_ATTEMPTS + 1):
		frappe.db.savepoint(SAVEPOINT)
		try:
			wait_for_concurrent_jobs(file_doc)
			delete()
			return
		except Exception as error:
			# Only this file: the files before are committed already.
			undo_attempt(SAVEPOINT)
			if not (isinstance(error, CONFLICTS) and attempt < MAX_ATTEMPTS):
				raise


def wait_for_concurrent_jobs(file_doc):
	"""The previous file's change fires the webhook and the tag reconciliation, which lock
	these rows for a moment; Frappe's delete_doc would fail at once instead of waiting.
	Business document first, then document, like them, so nobody deadlocks.
	"""
	if file_doc.attached_to_doctype and file_doc.attached_to_name:
		lock_attachments(file_doc.attached_to_doctype, file_doc.attached_to_name)
	if file_doc.svan_paperless_document_id:
		lock_files(str(file_doc.svan_paperless_document_id))


def check_paperless_reachable(synced_files, settings):
	"""Without Paperless NGX nothing is deleted - better before the first file than in between."""
	document_ids = sorted({str(f.svan_paperless_document_id) for f in synced_files})
	if not document_ids:
		return
	try:
		response = requests.get(
			settings.api_url.rstrip("/") + "/documents/",
			headers={"Authorization": f"Token {settings.get_password('api_token', raise_exception=False)}"},
			params={"id__in": ",".join(document_ids), "fields": "id", "page_size": 1},
			timeout=settings.api_call_timeout or 30,
		)
		response.raise_for_status()
	except Exception:
		frappe.throw(_("Paperless NGX cannot be reached. Nothing was deleted. Please try again later."))


def readable_reason(error):
	"""Readable for the user; the sync log keeps the error itself."""
	if isinstance(error, frappe.QueryDeadlockError | frappe.QueryTimeoutError):
		return _("Another process was working on these files at the same moment.")
	if isinstance(error, frappe.ValidationError | frappe.PermissionError):
		return str(error)
	return _("An unexpected error occurred, see the sync log.")


def _label(file_doc, translate=False):
	"""Log entries stay English, the message is translated."""
	if not translate:
		return f"{file_doc.file_name} ({'version' if is_version_file(file_doc) else 'original'})"
	label = _("{0} (version)") if is_version_file(file_doc) else _("{0} (original)")
	return label.format(escape_html(file_doc.file_name))
