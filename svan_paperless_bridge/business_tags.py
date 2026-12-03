# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""The tags of a business document are the union of the tags of its Paperless NGX
documents (bidirectional tag mappings). A tag added or removed in ERPNext goes to
all documents; one added or removed on a document in Paperless NGX only changes the
business document. Forward-only tags (bidirectional = 0) keep ERPNext's state on
every document. Import and inbox tags never take part.

Each synced file stores the tag IDs of its business document at the last
reconciliation (BASELINE_FIELD). Comparing with them tells a change made in ERPNext
from a change in Paperless NGX not processed yet. Empty means never reconciled: it
counts as no tags, and the comparison job reconciles such a business document once.

Only synced files count. Without any (the last document is gone), nothing happens:
the business document keeps its tags.
"""

import json
from contextlib import contextmanager

import frappe

from svan_paperless_bridge.file_versions import lock_attachments
from svan_paperless_bridge.tag_sync import (
	ensure_frappe_tag_for_paperless_id,
	ensure_paperless_tag_mapping,
	repair_stale_tag_id,
)
from svan_paperless_bridge.tag_transfer import (
	MISSING_DOCUMENTS,
	STALE_TAGS,
	existing_tag_ids,
	fetch_document_tags,
	fetch_inbox_tag_ids,
	modify_tags,
)
from svan_paperless_bridge.utils.conflict_retry import retry_on_conflict
from svan_paperless_bridge.utils.sync_log import log_sync_event
from svan_paperless_bridge.utils.whitelist import is_whitelisted

BASELINE_FIELD = "svan_paperless_synced_business_tags"
SOURCE = "business_tags.reconcile"
AFTER_COMMIT_FLAG = "svan_paperless_business_tags_after_commit"
DEFERRED_FLAG = "svan_paperless_business_tags_deferred"
RECONCILE_JOB = "svan_paperless_bridge.business_tags.reconcile_job"
MAX_ATTEMPTS = 2


def reconcile(doctype, name, settings, document_tags=None, rules=None):
	"""Reconcile the tags of one business document and commit, also what the caller did
	before. document_tags ({document ID: tag IDs}) saves loading them when the caller has
	them. Returns True if tags changed anywhere.
	"""
	# Repeating is safe: the changes are derived from the stored baseline again.
	return retry_on_conflict(lambda: Reconciliation(doctype, name, settings, document_tags, rules).run())


def reconcile_logged(doctype, name, settings, log_file=None, **kwargs):
	"""reconcile() for the triggers: a failure (also the last of several conflicts) is
	logged, the comparison job retries.
	"""
	try:
		return reconcile(doctype, name, settings, **kwargs)
	except Exception:
		log_sync_event(
			log_file,
			settings,
			"Error",
			SOURCE,
			title="Reconciling the tags failed - the comparison job retries",
			details=f"{doctype} {name}\n\n{frappe.get_traceback()}",
		)
		return False


def reconcile_after_commit(doctype, name):
	"""Reconcile in a background job once the open transaction is committed, e.g.
	after a file was deleted: no commit in the middle of a cascading deletion, and
	the job runs as Administrator (setting tags checks write permission).
	"""
	deferred = frappe.flags.get(DEFERRED_FLAG)
	if deferred is not None:
		deferred.add((doctype, name))
		return
	pending = frappe.flags.get(AFTER_COMMIT_FLAG)
	if pending is None:
		pending = frappe.flags[AFTER_COMMIT_FLAG] = set()
		frappe.db.after_commit.add(_enqueue_pending)
		frappe.db.after_rollback.add(lambda: frappe.flags.pop(AFTER_COMMIT_FLAG, None))
	pending.add((doctype, name))


@contextmanager
def reconciliations_deferred():
	"""For work committed piece by piece, e.g. a removal file by file: a job started after
	each commit would change the files still to come. Each business document is reconciled
	once, after the last commit.
	"""
	frappe.flags[DEFERRED_FLAG] = set()
	try:
		yield
	finally:
		pending = frappe.flags.pop(DEFERRED_FLAG, None) or set()
		for doctype, name in sorted(pending):
			reconcile_after_commit(doctype, name)
		if pending:
			frappe.db.commit()


def _enqueue_pending():
	for doctype, name in sorted(frappe.flags.pop(AFTER_COMMIT_FLAG, None) or ()):
		frappe.enqueue(RECONCILE_JOB, queue="short", doctype=doctype, name=name)


def reconcile_job(doctype, name):
	reconcile_logged(doctype, name, frappe.get_single("SVAN Paperless Settings"))
	frappe.db.commit()


def upload_tag_ids(file_doc, settings):
	"""Tags a new document gets: those of the business document no document
	carries yet, plus the forward-only ones. It keeps its own.
	"""
	try:
		rules = TagRules(settings)
	except Exception:
		# A new document must never wait for the inbox tags.
		rules = TagRules(settings, inbox_tag_ids=())
	doctype, name = file_doc.attached_to_doctype, file_doc.attached_to_name
	bidirectional, forward_only = business_tag_ids(doctype, name, rules, settings, file_doc.name)
	return sorted((bidirectional - stored_baseline(synced_files(doctype, name))) | forward_only)


def forget_tag(tag_id):
	"""Drop a tag deleted in Paperless NGX from every baseline: removing it from the
	business documents is no change made in ERPNext.
	"""
	for file_row in frappe.get_all(
		"File",
		filters={BASELINE_FIELD: ["like", f"%{int(tag_id)}%"]},
		fields=["name", BASELINE_FIELD],
	):
		baseline = json.loads(file_row.get(BASELINE_FIELD))
		if tag_id in baseline:
			baseline.remove(tag_id)
			frappe.db.set_value(
				"File", file_row.name, BASELINE_FIELD, json.dumps(baseline), update_modified=False
			)


def baseline_differs(files, document_tags, rules):
	"""Whether the tags of the documents differ from the stored baseline, so the
	comparison job reconciles: also for a file never reconciled or an unmapped tag.
	"""
	if any(not f.get(BASELINE_FIELD) for f in files):
		return True
	tag_ids = set().union(*document_tags) - rules.excluded
	if any(tag_id not in rules.by_id for tag_id in tag_ids):
		return True
	return {tag_id for tag_id in tag_ids if rules.is_bidirectional(tag_id)} != stored_baseline(files)


class TagRules:
	"""Tag mappings and the tags that never take part."""

	def __init__(self, settings, inbox_tag_ids=None):
		rows = frappe.get_all(
			"SVAN Paperless Tag Mapping", fields=["frappe_tag", "paperless_tag_id", "bidirectional"]
		)
		self.by_id = {row.paperless_tag_id: row for row in rows if row.paperless_tag_id}
		self.by_tag = {row.frappe_tag: row for row in rows if row.frappe_tag and row.paperless_tag_id}
		self.excluded = set(fetch_inbox_tag_ids(settings) if inbox_tag_ids is None else inbox_tag_ids)
		if (import_tag := self.by_tag.get(settings.import_tag)) is not None:
			self.excluded.add(import_tag.paperless_tag_id)

	def is_bidirectional(self, tag_id):
		row = self.by_id.get(tag_id)
		return bool(row and row.bidirectional) and tag_id not in self.excluded

	def forward_only_ids(self):
		return {tag_id for tag_id, row in self.by_id.items() if not row.bidirectional} - self.excluded

	def remember(self, tag_id, frappe_tag):
		"""A mapping just created (bidirectional, the field default)."""
		self.by_id[tag_id] = self.by_tag[frappe_tag] = frappe._dict(
			frappe_tag=frappe_tag, paperless_tag_id=tag_id, bidirectional=1
		)


class Reconciliation:
	def __init__(self, doctype, name, settings, document_tags=None, rules=None):
		self.doctype, self.name, self.settings = doctype, name, settings
		self.given_tags = document_tags or {}
		self.rules = rules
		self.skipped_removals = set()
		self.changes = []

	def run(self):
		if not is_whitelisted(self.doctype, self.settings):
			return False
		# The first read of the transaction: a row read before waiting for the lock fails
		# once the other process holding it has changed it.
		lock_attachments(self.doctype, self.name)
		if not frappe.db.exists(self.doctype, self.name):
			return False
		self.files = synced_files(self.doctype, self.name)
		if not self.files:
			return False
		self.log_file = self.files[0].name
		self.rules = self.rules or TagRules(self.settings)
		self.tags = self._document_tags()
		if not self.tags:
			return False
		if not self._distribute_erpnext_changes():
			return False
		union = self._union()
		self._apply_to_business_document(union)
		self._store_baseline(union)
		if self.changes:
			log_sync_event(
				self.log_file,
				self.settings,
				"Info",
				SOURCE,
				title="Tags reconciled",
				details=f"{self.doctype} {self.name}\n" + "\n".join(self.changes),
			)
		frappe.db.commit()
		return bool(self.changes)

	def _document_tags(self):
		"""Tags of the documents only this business document's files hold."""
		document_ids = sorted(
			{int(f.svan_paperless_document_id) for f in self.files} - _shared_documents(self)
		)
		given = {int(document_id): tags for document_id, tags in self.given_tags.items()}
		if set(document_ids) <= set(given):
			return {document_id: set(given[document_id]) for document_id in document_ids}
		return fetch_document_tags(document_ids, self.settings)

	def _distribute_erpnext_changes(self):
		for _attempt in range(MAX_ATTEMPTS):
			add, remove = self._erpnext_delta()
			touched = [d for d, tags in self.tags.items() if (add - tags) or (remove & tags)]
			if not touched:
				return True
			outcome = modify_tags(touched, add, remove, self.settings)
			if outcome is None:
				for document_id in touched:
					self.tags[document_id] = (self.tags[document_id] | add) - remove
				_touch_last_synced(add | remove)
				self.changes.append(f"Documents {touched}: added {sorted(add)}, removed {sorted(remove)}")
				return True
			if outcome == STALE_TAGS:
				self._repair_stale_tags(add, remove)
			elif outcome == MISSING_DOCUMENTS:
				self.tags = fetch_document_tags(sorted(self.tags), self.settings)
		log_sync_event(
			self.log_file,
			self.settings,
			"Error",
			SOURCE,
			title="Tags could not be transferred - the comparison job retries",
			details=f"{self.doctype} {self.name}",
		)
		return False

	def _erpnext_delta(self):
		"""Bidirectional tags added or removed in ERPNext since the baseline, and the
		forward-only state of the business document.
		"""
		bidirectional, forward_only = business_tag_ids(
			self.doctype, self.name, self.rules, self.settings, self.log_file
		)
		baseline = stored_baseline(self.files)
		removed = {t for t in baseline - bidirectional if self.rules.is_bidirectional(t)}
		add = (bidirectional - baseline) | forward_only
		remove = (removed | (self.rules.forward_only_ids() - forward_only)) - self.skipped_removals
		return add, remove

	def _repair_stale_tags(self, add, remove):
		stale = (add | remove) - existing_tag_ids(add | remove, self.settings)
		# Nothing to remove from a tag that is gone; a tag to add is created again by name.
		self.skipped_removals |= stale & remove
		for tag_id in stale & add:
			repair_stale_tag_id(self.log_file, tag_id, self.settings)
		self.rules = TagRules(self.settings, inbox_tag_ids=self.rules.excluded)

	def _union(self):
		union = set()
		for tag_id in set().union(*self.tags.values()) - self.rules.excluded:
			if tag_id not in self.rules.by_id:
				frappe_tag = ensure_frappe_tag_for_paperless_id(self.log_file, tag_id, self.settings)
				if not frappe_tag:
					continue
				self.rules.remember(tag_id, frappe_tag)
			if self.rules.is_bidirectional(tag_id):
				union.add(tag_id)
		return union

	def _apply_to_business_document(self, union):
		target = {self.rules.by_id[tag_id].frappe_tag for tag_id in union}
		current = set(_business_tags(self.doctype, self.name))
		managed = {
			tag
			for tag in current
			if (row := self.rules.by_tag.get(tag)) and self.rules.is_bidirectional(row.paperless_tag_id)
		}
		doc = frappe.get_doc(self.doctype, self.name)
		# change_watch must not flag the business document for a push of what came from Paperless NGX.
		frappe.flags.svan_paperless_applying_webhook_update = True
		try:
			for tag in sorted(target - current):
				self._change_tag(doc.add_tag, tag, "added")
			for tag in sorted(managed - target):
				self._change_tag(doc.remove_tag, tag, "removed")
		finally:
			frappe.flags.svan_paperless_applying_webhook_update = False

	def _change_tag(self, change, tag, verb):
		try:
			change(tag)
			self.changes.append(f'Business document: tag "{tag}" {verb}')
		except Exception:
			log_sync_event(
				self.log_file,
				self.settings,
				"Warn",
				SOURCE,
				title=f'Tag "{tag}" could not be {verb}',
				details=f"{self.doctype} {self.name}\n\n{frappe.get_traceback()}",
			)

	def _store_baseline(self, union):
		value = json.dumps(sorted(union))
		for file_row in self.files:
			frappe.db.set_value("File", file_row.name, BASELINE_FIELD, value, update_modified=False)


def business_tag_ids(doctype, name, rules, settings, log_file):
	"""Paperless NGX IDs of the business document's bidirectional and forward-only
	tags; a tag without mapping gets one.
	"""
	bidirectional, forward_only = set(), set()
	for tag in _business_tags(doctype, name):
		row = rules.by_tag.get(tag)
		if not row:
			if not (tag_id := ensure_paperless_tag_mapping(log_file, tag, settings)):
				continue
			rules.remember(tag_id, tag)
			row = rules.by_tag[tag]
		if row.paperless_tag_id in rules.excluded:
			continue
		(bidirectional if row.bidirectional else forward_only).add(row.paperless_tag_id)
	return bidirectional, forward_only


def synced_files(doctype, name):
	return frappe.get_all(
		"File",
		filters={
			"attached_to_doctype": doctype,
			"attached_to_name": name,
			"svan_paperless_sync_status": "synced",
			"svan_paperless_document_id": ["is", "set"],
		},
		fields=["name", "svan_paperless_document_id", BASELINE_FIELD],
		order_by="creation asc",
	)


def baseline_value(doctype, name):
	"""The stored baseline of a business document, for a file joining it (moved or
	imported); None without one.
	"""
	return next((f.get(BASELINE_FIELD) for f in synced_files(doctype, name) if f.get(BASELINE_FIELD)), None)


def stored_baseline(files):
	for file_row in files:
		if file_row.get(BASELINE_FIELD):
			return set(json.loads(file_row.get(BASELINE_FIELD)))
	return set()


def _shared_documents(reconciliation):
	"""Documents files of other business documents hold too (legacy data)."""
	document_ids = {f.svan_paperless_document_id for f in reconciliation.files}
	return {
		int(row.svan_paperless_document_id)
		for row in frappe.get_all(
			"File",
			filters={"svan_paperless_document_id": ["in", sorted(document_ids)]},
			fields=["svan_paperless_document_id", "attached_to_doctype", "attached_to_name"],
		)
		if (row.attached_to_doctype, row.attached_to_name) != (reconciliation.doctype, reconciliation.name)
	}


def _touch_last_synced(tag_ids):
	"""Like the upload: the mapping rows of the tags just transferred."""
	if tag_ids:
		frappe.db.set_value(
			"SVAN Paperless Tag Mapping",
			{"paperless_tag_id": ["in", sorted(tag_ids)]},
			"last_synced",
			frappe.utils.now_datetime(),
			update_modified=False,
		)


def _business_tags(doctype, name):
	# Not Document.get_tags(): it drops a tag.
	return frappe.get_all("Tag Link", filters={"document_type": doctype, "document_name": name}, pluck="tag")
