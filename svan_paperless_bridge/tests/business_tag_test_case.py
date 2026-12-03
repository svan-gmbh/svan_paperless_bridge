# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import frappe

from svan_paperless_bridge import business_tags
from svan_paperless_bridge.tests.paperless_test_case import INVOICE_DOCTYPE, PaperlessTestCase


class BusinessTagTestCase(PaperlessTestCase):
	"""An invoice with two synced files, each its own document."""

	def setUp(self):
		super().setUp()
		self.invoice = self.make_invoice()
		self.file_1 = self.synced_file(self.invoice, file_name="one.pdf")
		self.file_2 = self.synced_file(self.invoice, file_name="two.pdf")
		self.doc_1 = int(self.file_1.svan_paperless_document_id)
		self.doc_2 = int(self.file_2.svan_paperless_document_id)

	def both_files(self):
		return {"name": ["in", [self.file_1.name, self.file_2.name]]}

	def baselines(self):
		return set(frappe.get_all("File", filters=self.both_files(), pluck=business_tags.BASELINE_FIELD))

	def invoice_tags(self):
		return set(
			frappe.get_all(
				"Tag Link",
				filters={"document_type": INVOICE_DOCTYPE, "document_name": self.invoice.name},
				pluck="tag",
			)
		)

	def tag_id(self, label):
		return frappe.db.get_value(
			"SVAN Paperless Tag Mapping", {"frappe_tag": self.name(label)}, "paperless_tag_id"
		)
