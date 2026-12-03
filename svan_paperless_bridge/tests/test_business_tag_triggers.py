# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

from unittest.mock import patch

import frappe

from svan_paperless_bridge import business_tags
from svan_paperless_bridge.paperless_compare import compare_with_paperless
from svan_paperless_bridge.paperless_sync import sync_metadata_updates
from svan_paperless_bridge.patches import (
	add_svan_paperless_synced_business_tags_to_file as add_baseline_field,
)
from svan_paperless_bridge.tests.business_tag_test_case import BusinessTagTestCase
from svan_paperless_bridge.tests.paperless_test_case import INVOICE_DOCTYPE, make_pdf


class TestBusinessTagTriggers(BusinessTagTestCase):
	"""Each trigger reconciles the tags of the invoice with its two documents."""

	def test_upload_reconciles_once_synced(self):
		self.assertEqual(self.baselines(), {"[]"})

	def test_webhook_takes_tag_of_one_document_to_invoice_only(self):
		tag_id = self.paperless.create("tags", self.name("bla"))
		self.paperless.patch_document(self.doc_2, tags=[tag_id])

		self.webhook(self.doc_2)

		self.assertEqual(self.invoice_tags(), {self.name("bla")})
		self.assertEqual(self.document_tags(self.doc_1), set())

	def test_webhook_hands_pending_erpnext_tag_to_all_documents_first(self):
		self.invoice.add_tag(self.name("lala"))
		self.assertTrue(frappe.db.get_value("File", self.file_1.name, "svan_paperless_needs_update"))

		self.webhook(self.doc_1)

		tag_id = self.tag_id("lala")
		self.assertIn(tag_id, self.document_tags(self.doc_1))
		self.assertIn(tag_id, self.document_tags(self.doc_2))
		self.assertEqual(self.invoice_tags(), {self.name("lala")})

	def test_push_keeps_tags_set_in_paperless(self):
		own_id = self.paperless.create("tags", self.name("own"))
		self.paperless.patch_document(self.doc_2, tags=[own_id])
		self.invoice.add_tag(self.name("lala"))

		sync_metadata_updates(enforce_limits=False)

		self.assertEqual(self.document_tags(self.doc_2), {own_id, self.tag_id("lala")})
		self.assertEqual(self.document_tags(self.doc_1), {self.tag_id("lala")})
		self.assertEqual(self.invoice_tags(), {self.name("lala"), self.name("own")})

	def test_new_document_keeps_own_tags_and_gets_none_carried(self):
		self.invoice.add_tag(self.name("lala"))
		sync_metadata_updates(enforce_limits=False)

		file_3 = self.synced_file(self.invoice, file_name="three.pdf")

		self.assertEqual(self.document_tags(int(file_3.reload().svan_paperless_document_id)), set())
		self.assertEqual(self.invoice_tags(), {self.name("lala")})

	def test_deleted_document_takes_its_tags_after_commit(self):
		tag_id = self.paperless.create("tags", self.name("blubb"))
		self.paperless.patch_document(self.doc_1, tags=[tag_id])
		self.webhook(self.doc_1)

		frappe.delete_doc("File", self.file_1.name)
		self.assertEqual(self.invoice_tags(), {self.name("blubb")})
		self.run_after_commit_reconciliations()

		self.assertEqual(self.invoice_tags(), set())

	def test_last_deleted_document_leaves_tags(self):
		self.invoice.add_tag(self.name("lala"))
		sync_metadata_updates(enforce_limits=False)

		frappe.delete_doc("File", self.file_1.name)
		frappe.delete_doc("File", self.file_2.name)
		self.run_after_commit_reconciliations()

		self.assertEqual(self.invoice_tags(), {self.name("lala")})

	def test_adopted_document_keeps_its_tags(self):
		own_id = self.paperless.create("tags", self.name("own"))
		content = make_pdf()
		orphan_id = self.paperless.upload(content, self.name("orphan"))
		self.paperless.patch_document(orphan_id, tags=[own_id])

		file_3 = self.synced_file(self.invoice, file_name="three.pdf", content=content)

		self.assertEqual(int(file_3.svan_paperless_document_id), orphan_id)
		self.assertEqual(self.document_tags(orphan_id), {own_id})
		self.assertEqual(self.invoice_tags(), {self.name("own")})

	def test_document_deleted_in_paperless_takes_its_tags(self):
		tag_id = self.paperless.create("tags", self.name("blubb"))
		self.paperless.patch_document(self.doc_1, tags=[tag_id])
		self.webhook(self.doc_1)
		self.paperless.delete_document(self.doc_1)

		compare_with_paperless(enforce_limits=False)
		self.run_after_commit_reconciliations()

		self.assertFalse(frappe.db.exists("File", self.file_1.name))
		self.assertEqual(self.invoice_tags(), set())

	def test_archived_document_takes_its_tags(self):
		self.settings.archive_deleted_files = 1
		self.settings.save()
		tag_id = self.paperless.create("tags", self.name("blubb"))
		self.paperless.patch_document(self.doc_1, tags=[tag_id])
		self.webhook(self.doc_1)

		frappe.delete_doc("File", self.file_1.name)
		self.run_after_commit_reconciliations()

		self.assertEqual(self.invoice_tags(), set())
		self.assertEqual(self.document_tags(self.doc_1), {tag_id})

	def test_doctype_whitelisted_again_hands_erpnext_tags_to_documents(self):
		fields = ("document_type", "party_fieldname", "paperless_document_type_name")
		whitelist = [{f: row.get(f) for f in fields} for row in self.settings.whitelisted_doctypes]
		self.settings.set("whitelisted_doctypes", [])
		self.settings.save()
		self.invoice.add_tag(self.name("lala"))
		self.settings.set("whitelisted_doctypes", whitelist)
		self.settings.save()

		sync_metadata_updates(enforce_limits=False)

		tag_id = self.tag_id("lala")
		self.assertIn(tag_id, self.document_tags(self.doc_1))
		self.assertIn(tag_id, self.document_tags(self.doc_2))

	def test_comparison_catches_lost_webhook(self):
		tag_id = self.paperless.create("tags", self.name("bla"))
		self.paperless.patch_document(self.doc_2, tags=[tag_id])

		compare_with_paperless(enforce_limits=False)

		self.assertEqual(self.invoice_tags(), {self.name("bla")})

	def test_comparison_reconciles_invoice_without_tags_once(self):
		frappe.db.set_value("File", self.both_files(), business_tags.BASELINE_FIELD, None)

		with patch(
			"svan_paperless_bridge.paperless_compare.reconcile_logged", wraps=business_tags.reconcile_logged
		) as reconcile:
			compare_with_paperless(enforce_limits=False)
			compare_with_paperless(enforce_limits=False)

		calls = [c.args[:2] for c in reconcile.call_args_list]
		self.assertEqual(calls.count((INVOICE_DOCTYPE, self.invoice.name)), 1)
		self.assertEqual(self.baselines(), {"[]"})

	def test_migration_reconciles_every_invoice_once_and_takes_nothing_away(self):
		other = self.make_invoice()
		other_file = self.synced_file(other, file_name="other.pdf")
		other_doc = int(other_file.svan_paperless_document_id)
		own_id = self.paperless.create("tags", self.name("own"))
		self.paperless.patch_document(other_doc, tags=[own_id])
		frappe.flags.svan_paperless_applying_webhook_update = True
		other.add_tag(self.name("lala"))
		frappe.flags.svan_paperless_applying_webhook_update = False
		# The state before the patch: no baseline anywhere.
		frappe.db.set_value("File", {"name": ["is", "set"]}, business_tags.BASELINE_FIELD, None)
		matching = self.paperless.get(f"/tags/{own_id}/")["matching_algorithm"]

		add_baseline_field.execute()
		with patch(
			"svan_paperless_bridge.paperless_compare.reconcile_logged", wraps=business_tags.reconcile_logged
		) as reconcile:
			compare_with_paperless(enforce_limits=False)

		self.assertEqual(
			{c.args[:2] for c in reconcile.call_args_list},
			{(INVOICE_DOCTYPE, self.invoice.name), (INVOICE_DOCTYPE, other.name)},
		)
		self.assertEqual(self.baselines(), {"[]"})
		self.assertEqual(self.document_tags(other_doc), {own_id, self.tag_id("lala")})
		self.assertEqual(self.paperless.get(f"/tags/{own_id}/")["matching_algorithm"], matching)
		self.assertEqual(
			set(frappe.get_all("Tag Link", filters={"document_name": other.name}, pluck="tag")),
			{self.name("lala"), self.name("own")},
		)
