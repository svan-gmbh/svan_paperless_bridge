# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import json
from unittest.mock import patch

import frappe

from svan_paperless_bridge import business_tags
from svan_paperless_bridge.paperless_compare import compare_with_paperless
from svan_paperless_bridge.paperless_sync import reconcile_metadata_changes, sync_metadata_updates
from svan_paperless_bridge.tests.business_tag_test_case import BusinessTagTestCase
from svan_paperless_bridge.tests.paperless_test_case import INVOICE_DOCTYPE


class TestBusinessTagCases(BusinessTagTestCase):
	"""The example and the edge cases of issue #47, through the real triggers."""

	def test_example_from_the_issue(self):
		bla, blubb = (self.paperless.create("tags", self.name(label)) for label in ("bla", "blubb"))

		self.paperless.patch_document(self.doc_2, tags=[bla])
		self.webhook(self.doc_2)
		self.assertEqual(self.invoice_tags(), {self.name("bla")})

		self.paperless.patch_document(self.doc_1, tags=[blubb])
		self.webhook(self.doc_1)
		self.assertEqual(self.invoice_tags(), {self.name("bla"), self.name("blubb")})

		self.invoice.add_tag(self.name("lala"))
		sync_metadata_updates(enforce_limits=False)
		lala = self.tag_id("lala")
		self.assertEqual(self.document_tags(self.doc_1), {blubb, lala})
		self.assertEqual(self.document_tags(self.doc_2), {bla, lala})

		self.paperless.patch_document(self.doc_2, tags=[bla])
		self.webhook(self.doc_2)
		self.assertEqual(self.invoice_tags(), {self.name("bla"), self.name("blubb"), self.name("lala")})

		frappe.delete_doc("File", self.file_1.name)
		self.run_after_commit_reconciliations()
		self.assertEqual(self.invoice_tags(), {self.name("bla")})

		frappe.delete_doc("File", self.file_2.name)
		self.run_after_commit_reconciliations()
		self.assertEqual(self.invoice_tags(), {self.name("bla")})

	def test_last_document_gone_in_paperless_leaves_tags_and_next_gets_all(self):
		self.invoice.add_tag(self.name("lala"))
		sync_metadata_updates(enforce_limits=False)
		self.paperless.delete_document(self.doc_1)
		self.paperless.delete_document(self.doc_2)

		compare_with_paperless(enforce_limits=False)
		self.run_after_commit_reconciliations()

		self.assertEqual(self.invoice_tags(), {self.name("lala")})
		file_3 = self.synced_file(self.invoice, file_name="three.pdf")
		self.assertEqual(self.document_tags(int(file_3.svan_paperless_document_id)), {self.tag_id("lala")})

	def test_last_document_archived_leaves_tags(self):
		self.settings.archive_deleted_files = 1
		self.settings.save()
		self.invoice.add_tag(self.name("lala"))
		sync_metadata_updates(enforce_limits=False)

		frappe.delete_doc("File", self.file_1.name)
		frappe.delete_doc("File", self.file_2.name)
		self.run_after_commit_reconciliations()

		self.assertEqual(self.invoice_tags(), {self.name("lala")})

	def test_cascading_deletion_reconciles_only_after_the_commit(self):
		with patch.object(business_tags, "reconcile", wraps=business_tags.reconcile) as reconcile:
			frappe.delete_doc(INVOICE_DOCTYPE, self.invoice.name)
			self.assertFalse(reconcile.called)
			self.assertIn(
				(INVOICE_DOCTYPE, self.invoice.name), frappe.flags.get(business_tags.AFTER_COMMIT_FLAG)
			)
			self.run_after_commit_reconciliations()

		self.assertFalse(frappe.db.exists("File", self.file_1.name))
		self.assertIsNone(self.paperless.document(self.doc_1))

	def test_forward_only_tag_stays_when_a_document_is_deleted(self):
		self.invoice.add_tag(self.name("nur-erp"))
		sync_metadata_updates(enforce_limits=False)
		frappe.db.set_value(
			"SVAN Paperless Tag Mapping", {"frappe_tag": self.name("nur-erp")}, "bidirectional", 0
		)

		frappe.delete_doc("File", self.file_1.name)
		self.run_after_commit_reconciliations()

		self.assertEqual(self.invoice_tags(), {self.name("nur-erp")})
		self.assertIn(self.tag_id("nur-erp"), self.document_tags(self.doc_2))

	def test_pending_upload_neither_counts_nor_blocks(self):
		with self.paperless_unreachable():
			file_3 = self.attach_file(self.invoice, file_name="three.pdf")
		self.assertEqual(file_3.reload().svan_paperless_sync_status, "pending")
		bla = self.paperless.create("tags", self.name("bla"))
		self.paperless.patch_document(self.doc_1, tags=[bla])

		self.webhook(self.doc_1)

		self.assertEqual(self.invoice_tags(), {self.name("bla")})
		self.assertEqual(self.run_sync(file_3), "synced")
		self.assertEqual(file_3.reload().get(business_tags.BASELINE_FIELD), json.dumps([bla]))
		# The new document got no tag: bla is carried by a document already.
		self.assertEqual(self.document_tags(int(file_3.svan_paperless_document_id)), set())

	def test_tag_added_in_erpnext_and_removed_in_paperless_lands_on_all_documents(self):
		frappe.get_doc({"doctype": "Tag", "name": self.name("lala")}).insert(ignore_if_duplicate=True)
		lala = self.paperless.create("tags", self.name("lala"))
		self.paperless.patch_document(self.doc_1, tags=[lala])
		frappe.get_doc(
			{
				"doctype": "SVAN Paperless Tag Mapping",
				"frappe_tag": self.name("lala"),
				"paperless_tag_id": lala,
			}
		).insert()
		# Before the webhook of that change arrives, it is undone in Paperless NGX and added in ERPNext.
		self.paperless.patch_document(self.doc_1, tags=[])
		self.invoice.add_tag(self.name("lala"))

		sync_metadata_updates(enforce_limits=False)

		self.assertEqual(self.document_tags(self.doc_1), {lala})
		self.assertEqual(self.document_tags(self.doc_2), {lala})
		self.assertEqual(self.invoice_tags(), {self.name("lala")})

	def test_tag_deleted_in_paperless_leaves_invoice_and_baseline(self):
		self.invoice.add_tag(self.name("lala"))
		sync_metadata_updates(enforce_limits=False)
		lala = self.tag_id("lala")
		self.paperless.delete("tags", lala)

		reconcile_metadata_changes(enforce_limits=False)

		self.assertEqual(self.invoice_tags(), set())
		self.assertEqual(self.baselines(), {"[]"})

	def test_stale_tag_to_add_is_created_again_by_name(self):
		frappe.get_doc({"doctype": "Tag", "name": self.name("lala")}).insert(ignore_if_duplicate=True)
		lala = self.paperless.create("tags", self.name("lala"))
		frappe.get_doc(
			{
				"doctype": "SVAN Paperless Tag Mapping",
				"frappe_tag": self.name("lala"),
				"paperless_tag_id": lala,
			}
		).insert()
		self.paperless.delete("tags", lala)
		frappe.flags.svan_paperless_applying_webhook_update = True
		self.invoice.add_tag(self.name("lala"))
		frappe.flags.svan_paperless_applying_webhook_update = False

		business_tags.reconcile(INVOICE_DOCTYPE, self.invoice.name, self.settings)

		recreated = self.tag_id("lala")
		self.assertNotEqual(recreated, lala)
		self.assertEqual(self.document_tags(self.doc_1), {recreated})
		self.assertEqual(self.document_tags(self.doc_2), {recreated})

	def test_stale_tag_to_remove_is_skipped(self):
		self.invoice.add_tag(self.name("lala"))
		sync_metadata_updates(enforce_limits=False)
		lala = self.tag_id("lala")
		self.paperless.delete("tags", lala)
		bla = self.paperless.create("tags", self.name("bla"))
		self.paperless.patch_document(self.doc_1, tags=[bla])
		frappe.flags.svan_paperless_applying_webhook_update = True
		self.invoice.remove_tag(self.name("lala"))
		# Another tag added at the same time: the call to remove lala reaches Paperless NGX.
		self.invoice.add_tag(self.name("neu"))
		frappe.flags.svan_paperless_applying_webhook_update = False

		self.assertTrue(business_tags.reconcile(INVOICE_DOCTYPE, self.invoice.name, self.settings))

		neu = self.tag_id("neu")
		self.assertEqual(self.document_tags(self.doc_1), {bla, neu})
		self.assertEqual(self.document_tags(self.doc_2), {neu})
		self.assertEqual(self.invoice_tags(), {self.name("bla"), self.name("neu")})
		self.assertEqual(self.baselines(), {json.dumps(sorted([bla, neu]))})

	def test_baseline_id_without_mapping_is_never_removed_from_documents(self):
		own = self.paperless.create("tags", self.name("own"))
		self.paperless.patch_document(self.doc_1, tags=[own])
		# In the baseline, not on the invoice, no mapping: looks like removed in ERPNext, but is not.
		frappe.db.set_value("File", self.both_files(), business_tags.BASELINE_FIELD, json.dumps([own]))

		business_tags.reconcile(INVOICE_DOCTYPE, self.invoice.name, self.settings)

		self.assertEqual(self.document_tags(self.doc_1), {own})
		self.assertEqual(self.invoice_tags(), {self.name("own")})
