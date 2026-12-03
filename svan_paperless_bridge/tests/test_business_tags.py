# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import frappe

from svan_paperless_bridge import business_tags
from svan_paperless_bridge.tests.business_tag_test_case import BusinessTagTestCase
from svan_paperless_bridge.tests.paperless_test_case import INVOICE_DOCTYPE


class TestBusinessTags(BusinessTagTestCase):
	"""The tags of an invoice are the union of the tags of its two documents."""

	def setUp(self):
		super().setUp()
		self.reconcile()

	def test_tag_on_one_document_reaches_invoice_only(self):
		tag_id = self.paperless.create("tags", self.name("bla"))
		self.paperless.patch_document(self.doc_2, tags=[tag_id])

		self.reconcile()

		self.assertEqual(self.invoice_tags(), {self.name("bla")})
		self.assertEqual(self.document_tags(self.doc_1), set())

	def test_tag_added_in_erpnext_goes_to_all_documents(self):
		self.invoice.add_tag(self.name("lala"))

		self.reconcile()

		tag_id = self.tag_id("lala")
		self.assertIn(tag_id, self.document_tags(self.doc_1))
		self.assertIn(tag_id, self.document_tags(self.doc_2))

	def test_reconciled_without_tags_differs_from_never_reconciled(self):
		files = business_tags.synced_files(INVOICE_DOCTYPE, self.invoice.name)
		rules = business_tags.TagRules(self.settings)

		self.assertEqual({f[business_tags.BASELINE_FIELD] for f in files}, {"[]"})
		self.assertFalse(business_tags.baseline_differs(files, [set(), set()], rules))
		files[0][business_tags.BASELINE_FIELD] = None
		self.assertTrue(business_tags.baseline_differs(files, [set(), set()], rules))

	def test_new_tag_is_created_without_automatic_matching(self):
		self.invoice.add_tag(self.name("lala"))

		self.reconcile()

		self.assertEqual(self.paperless.get(f"/tags/{self.tag_id('lala')}/")["matching_algorithm"], 0)

	def test_tag_removed_in_erpnext_leaves_all_documents(self):
		self.invoice.add_tag(self.name("lala"))
		self.reconcile()

		mapping = {"frappe_tag": self.name("lala")}
		frappe.db.set_value("SVAN Paperless Tag Mapping", mapping, "last_synced", None)

		self.invoice.remove_tag(self.name("lala"))
		self.reconcile()

		self.assertEqual(self.document_tags(self.doc_1) | self.document_tags(self.doc_2), set())
		# Like the upload, the transfer stamps the mapping.
		self.assertTrue(frappe.db.get_value("SVAN Paperless Tag Mapping", mapping, "last_synced"))

	def test_tag_removed_on_one_document_stays_while_another_carries_it(self):
		self.invoice.add_tag(self.name("lala"))
		self.reconcile()

		self.paperless.patch_document(self.doc_2, tags=[])
		self.reconcile()

		self.assertEqual(self.invoice_tags(), {self.name("lala")})
		self.assertEqual(self.document_tags(self.doc_2), set())

	def test_tag_removed_on_every_document_leaves_invoice(self):
		self.invoice.add_tag(self.name("lala"))
		self.reconcile()

		self.paperless.patch_document(self.doc_1, tags=[])
		self.paperless.patch_document(self.doc_2, tags=[])
		self.reconcile()

		self.assertEqual(self.invoice_tags(), set())

	def test_no_document_left_keeps_tags(self):
		self.invoice.add_tag(self.name("lala"))
		self.reconcile()
		frappe.db.set_value("File", self.both_files(), "svan_paperless_sync_status", "deleted")

		self.assertFalse(self.reconcile())

		self.assertEqual(self.invoice_tags(), {self.name("lala")})

	def test_forward_only_tag_follows_erpnext_only(self):
		self.invoice.add_tag(self.name("nur-erp"))
		self.reconcile()
		frappe.db.set_value(
			"SVAN Paperless Tag Mapping", {"frappe_tag": self.name("nur-erp")}, "bidirectional", 0
		)
		tag_id = self.tag_id("nur-erp")

		self.paperless.patch_document(self.doc_2, tags=[])
		self.reconcile()

		self.assertIn(tag_id, self.document_tags(self.doc_2))
		self.invoice.remove_tag(self.name("nur-erp"))
		self.reconcile()
		self.assertEqual(self.document_tags(self.doc_1) | self.document_tags(self.doc_2), set())

	def test_inbox_tag_never_takes_part(self):
		inbox_id = self.paperless.create("tags", self.name("Inbox"), is_inbox_tag=True, matching_algorithm=0)
		self.paperless.patch_document(self.doc_1, tags=[inbox_id])

		self.reconcile()

		self.assertEqual(self.invoice_tags(), set())
		self.assertIn(inbox_id, self.document_tags(self.doc_1, inbox=True))
		self.assertNotIn(inbox_id, self.document_tags(self.doc_2, inbox=True))

	def test_never_reconciled_takes_nothing_away(self):
		own_id = self.paperless.create("tags", self.name("own"))
		self.paperless.patch_document(self.doc_1, tags=[own_id])
		self.invoice.add_tag(self.name("lala"))
		frappe.db.set_value("File", self.both_files(), business_tags.BASELINE_FIELD, None)

		self.reconcile()

		self.assertEqual(self.invoice_tags(), {self.name("own"), self.name("lala")})
		self.assertEqual(self.document_tags(self.doc_1), {own_id, self.tag_id("lala")})
		self.assertEqual(self.document_tags(self.doc_2), {self.tag_id("lala")})

	def test_new_document_gets_only_tags_no_document_carries(self):
		self.invoice.add_tag(self.name("lala"))
		self.reconcile()
		file_3 = self.attach_file(self.invoice, file_name="three.pdf")

		self.assertEqual(business_tags.upload_tag_ids(file_3, self.settings), [])
		frappe.db.set_value("File", self.both_files(), "svan_paperless_sync_status", "deleted")
		self.assertEqual(business_tags.upload_tag_ids(file_3, self.settings), [self.tag_id("lala")])

	def reconcile(self):
		return business_tags.reconcile(INVOICE_DOCTYPE, self.invoice.name, self.settings)
