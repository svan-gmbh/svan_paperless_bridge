# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Developer regression tests, derived from the code: a conflict with another process
makes the tag reconciliation start again in a fresh transaction.
"""

from unittest.mock import patch

import frappe

from svan_paperless_bridge import business_tags, paperless_sync
from svan_paperless_bridge.tests.business_tag_test_case import BusinessTagTestCase
from svan_paperless_bridge.tests.paperless_test_case import INVOICE_DOCTYPE
from svan_paperless_bridge.utils.conflict_retry import MAX_ATTEMPTS

SYNC_LOG = "SVAN Paperless Sync Log"
FAILED = "Reconciling the tags failed - the comparison job retries"


class TestReconciliationConflicts(BusinessTagTestCase):
	def setUp(self):
		super().setUp()
		self.reconcile()
		self.invoice.add_tag(self.name("lala"))

	def reconcile(self):
		return business_tags.reconcile_logged(INVOICE_DOCTYPE, self.invoice.name, self.settings)

	def failed(self):
		return frappe.db.exists(SYNC_LOG, {"title": FAILED, "details": ["like", f"%{self.invoice.name}%"]})

	def test_conflict_tried_again_in_a_fresh_transaction(self):
		calls = self.conflicts((business_tags, "lock_attachments"), times=1)

		self.assertTrue(self.reconcile())

		self.assertEqual(len(calls), 2)
		self.assertIn(self.tag_id("lala"), self.document_tags(self.doc_1))
		self.assertFalse(self.failed())

	def test_last_conflict_leaves_the_error_for_the_comparison(self):
		calls = self.conflicts((business_tags, "lock_attachments"), times=99)

		self.assertFalse(self.reconcile())

		self.assertEqual(len(calls), MAX_ATTEMPTS)
		self.assertTrue(self.failed())
		self.assertEqual(self.baselines(), {"[]"})

	def test_repeat_after_the_tags_were_sent_sends_nothing_twice(self):
		self.conflicts((business_tags, "_touch_last_synced"), times=1)
		sent = []
		real = business_tags.modify_tags

		def modify_tags(*args, **kwargs):
			sent.append(args[:3])
			return real(*args, **kwargs)

		with patch.object(business_tags, "modify_tags", side_effect=modify_tags):
			# The second attempt finds the tags transferred already: nothing left to change.
			self.reconcile()

		tag_id = self.tag_id("lala")
		self.assertEqual(len(sent), 1)
		self.assertIn(tag_id, self.document_tags(self.doc_1))
		self.assertIn(tag_id, self.document_tags(self.doc_2))
		self.assertEqual(self.baselines(), {f"[{tag_id}]"})
		self.assertFalse(self.failed())

	def test_finished_upload_committed_before_its_reconciliation(self):
		order = []
		frappe.local.db.commit.side_effect = lambda *args, **kwargs: order.append("commit")
		self._start(
			patch.object(
				paperless_sync, "reconcile_logged", side_effect=lambda *a, **k: order.append("reconcile")
			)
		)
		file_doc = self.synced_file(self.invoice, file_name="three.pdf")
		frappe.db.set_value("File", file_doc.name, "svan_paperless_sync_status", "syncing")
		order.clear()

		paperless_sync.process_syncing_file(file_doc.name, self.settings)

		self.assertEqual(order[-2:], ["commit", "reconcile"])
