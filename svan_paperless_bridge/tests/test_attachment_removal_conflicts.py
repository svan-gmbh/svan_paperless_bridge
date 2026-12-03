# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Removal of same-named attachments while other jobs change the same rows: on a
conflict MariaDB ends the transaction, the server tries the file again.
"""

from unittest.mock import patch

import frappe

from svan_paperless_bridge import attachment_removal, paperless_delete
from svan_paperless_bridge.business_tags import RECONCILE_JOB
from svan_paperless_bridge.tests.paperless_test_case import INVOICE_DOCTYPE
from svan_paperless_bridge.tests.test_attachment_removal import SYNC_LOG, AttachmentRemovalTestCase

STOPPED = "Removal of attachments stopped"


class ConflictTestCase(AttachmentRemovalTestCase):
	def emulate_commits(self):
		"""The callbacks of a commit, without committing: the test's data must stay."""

		def commit(*args, **kwargs):
			frappe.db.before_rollback.reset()
			frappe.db.after_rollback.reset()
			frappe.db.before_commit.run()
			frappe.db.after_commit.run()

		frappe.local.db.commit.side_effect = commit

	def assert_all_removed(self):
		self.assertEqual(self.attachments(), [])
		self.assertFalse(frappe.db.exists(SYNC_LOG, {"title": STOPPED}))


class TestConflicts(ConflictTestCase):
	def test_conflict_is_tried_again(self):
		calls = self.conflicts((attachment_removal, "lock_attachments"), times=1)

		self.remove(self.original, self.version)

		self.assert_all_removed()
		self.assertIsNone(self.paperless.document(self.document_id))
		self.assertEqual(len(calls), 3)

	def test_three_conflicts_stop_with_a_report(self):
		calls = self.conflicts((attachment_removal, "lock_attachments"), times=99)

		with self.assertRaises(frappe.ValidationError) as stopped:
			self.remove(self.original, self.version)

		self.assertEqual(len(calls), attachment_removal.MAX_ATTEMPTS)
		self.assertIn("at the same moment", str(stopped.exception))
		self.assert_nothing_deleted()
		self.assertTrue(frappe.db.exists(SYNC_LOG, {"reference_file": self.version.name, "title": STOPPED}))

	def test_version_deleted_in_paperless_before_the_conflict(self):
		"""The second attempt deletes it again: Paperless NGX answers 404, a success."""
		self.conflicts((paperless_delete, "_hand_over_document"), times=1)

		self.remove(self.original, self.version)

		self.assert_all_removed()
		self.assertIn(self.document_id, self.paperless.trashed_ids())

	def test_tags_reconciled_once_after_the_last_file(self):
		self.emulate_commits()
		started = []

		def enqueue(method, *args, **kwargs):
			if method == RECONCILE_JOB:
				started.append((kwargs["doctype"], kwargs["name"], len(self.attachments())))

		with patch.object(frappe, "enqueue", side_effect=enqueue):
			self.remove(self.original, self.version)

		self.assertEqual(started, [(INVOICE_DOCTYPE, self.invoice.name, 0)])


class TestConflictsWithArchive(ConflictTestCase):
	def setUp(self):
		super().setUp()
		self.settings.archive_deleted_files = 1
		self.settings.save()

	def test_archive_mark_taken_back_and_set_once_again(self):
		self.emulate_commits()
		self.conflicts((paperless_delete, "_hand_over_document"), times=1)

		self.remove(self.original, self.version)

		self.assert_all_removed()
		document = self.paperless.document(self.document_id)
		self.assertEqual(document["title"].count("(archived)"), 1)
		self.assertEqual([v["version_label"].count("(archived)") for v in document["versions"]], [1, 1])
