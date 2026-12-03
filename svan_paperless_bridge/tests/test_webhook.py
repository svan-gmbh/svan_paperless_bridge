# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

from unittest.mock import patch

import frappe
from frappe.model.document import Document

from svan_paperless_bridge import paperless_user
from svan_paperless_bridge.paperless_user import PAPERLESS_USER, ensure_paperless_user
from svan_paperless_bridge.tests.paperless_test_case import (
	INVOICE_DOCTYPE,
	PARTY_DOCTYPE,
	WEBHOOK_SECRET,
	PaperlessTestCase,
)
from svan_paperless_bridge.webhook_sync import receive_update


class TestWebhook(PaperlessTestCase):
	"""Changes are made in Paperless NGX, then the webhook call is simulated.

	Paperless NGX's own "Document Updated" workflow may additionally notify the
	site it is set up for; that site finds no File for these documents.
	"""

	def setUp(self):
		super().setUp()
		ensure_paperless_user()
		self.party = self.make_party("ACME Ltd")
		self.invoice = self.make_invoice(party=self.party.name, reference_no="RE-1", due_date="2026-03-17")
		self.invoice.add_tag(self.name("Urgent"))
		self.file_doc = self.synced_file(self.invoice)
		self.document_id = int(self.file_doc.svan_paperless_document_id)

	def test_missing_secret_is_rejected(self):
		with patch("frappe.get_request_header", return_value=None):
			self.assertRaises(frappe.PermissionError, receive_update, document_id=self.document_id)

	def test_wrong_secret_is_rejected(self):
		with patch("frappe.get_request_header", return_value="guessed"):
			self.assertRaises(frappe.PermissionError, receive_update, document_id=self.document_id)

	def test_tag_added_in_paperless_is_added_to_business_document(self):
		paid_id = self.paperless.create("tags", self.name("Paid"))
		self.paperless.patch_document(self.document_id, tags=[*self._document()["tags"], paid_id])

		self._receive()

		self.assertIn(self.name("Paid"), self._tags())
		self.assertTrue(frappe.db.exists("SVAN Paperless Tag Mapping", {"frappe_tag": self.name("Paid")}))

	def test_tag_removed_in_paperless_is_removed(self):
		self.paperless.patch_document(self.document_id, tags=[])

		self._receive()

		self.assertNotIn(self.name("Urgent"), self._tags())

	def test_forward_only_tag_is_kept(self):
		frappe.db.set_value(
			"SVAN Paperless Tag Mapping", {"frappe_tag": self.name("Urgent")}, "bidirectional", 0
		)
		self.paperless.patch_document(self.document_id, tags=[])

		self._receive()

		self.assertIn(self.name("Urgent"), self._tags())

	def test_custom_field_value_is_applied_without_ping_pong(self):
		field_id = self._map("reference_no", "Reference", "string")
		self._set_paperless_value(field_id, "RE-from-paperless")

		self._receive()

		self.assertEqual(self.invoice.reload().reference_no, "RE-from-paperless")
		self.assertEqual(self.file_doc.reload().svan_paperless_needs_update, 0)

	def test_removed_custom_field_value_clears_field(self):
		field_id = self._map("reference_no", "Reference", "string")
		self._set_paperless_value(field_id, "RE-1")
		self._receive()
		self.paperless.patch_document(self.document_id, custom_fields=[])

		self._receive()

		self.assertFalse(self.invoice.reload().reference_no)

	def test_unchanged_date_does_not_rewrite_document(self):
		field_id = self._map("due_date", "Due", "date")
		self._set_paperless_value(field_id, "2026-03-17")
		modified = self.invoice.reload().modified

		self._receive()

		self.assertEqual(self.invoice.reload().modified, modified)

	def test_correspondent_of_other_party_relinks(self):
		other = self.make_party("Globex")
		correspondent_id = self.paperless.create("correspondents", self.name("Globex"))
		self.paperless.patch_document(self.document_id, correspondent=correspondent_id)

		self._receive()

		self.assertEqual(self.invoice.reload().party, other.name)

	def test_removed_correspondent_clears_party(self):
		self.paperless.patch_document(self.document_id, correspondent=None)

		self._receive()

		self.assertFalse(self.invoice.reload().party)

	def test_ambiguous_correspondent_leaves_party(self):
		self.make_party("Twin")
		self.make_party("Twin")
		correspondent_id = self.paperless.create("correspondents", self.name("Twin"))
		self.paperless.patch_document(self.document_id, correspondent=correspondent_id)

		self._receive()

		self.assertEqual(self.invoice.reload().party, self.party.name)

	def test_custom_field_value_is_attributed_to_paperless_user_in_its_language(self):
		earlier = self._write_version()
		field_id = self._map("reference_no", "Reference", "string")
		self._set_paperless_value(field_id, "RE-from-paperless")
		saves = self._record_invoice_saves()

		self._receive_in_english()

		self.assertEqual(saves, [("Administrator", "de")])
		self.assert_attributed_to(PAPERLESS_USER)
		self.assertEqual(frappe.db.get_value("Version", earlier, "owner"), "Administrator")
		self.assert_request_state_restored()

	def test_correspondent_change_is_attributed_to_paperless_user(self):
		self.make_party("Globex")
		correspondent_id = self.paperless.create("correspondents", self.name("Globex"))
		self.paperless.patch_document(self.document_id, correspondent=correspondent_id)
		saves = self._record_invoice_saves()

		self._receive_in_english()

		self.assertEqual(saves, [("Administrator", "de")])
		self.assert_attributed_to(PAPERLESS_USER)

	def test_validation_reading_a_linked_record_with_the_users_permissions_passes(self):
		# ERPNext's Sales Order reads every Item with check_permission() on save.
		field_id = self._map("reference_no", "Reference", "string")
		self._set_paperless_value(field_id, "RE-from-paperless")
		self._record_invoice_saves(read_linked_party=True)

		self._receive_in_english()

		self.assertEqual(self.invoice.reload().reference_no, "RE-from-paperless", self._apply_warning())
		self.assert_attributed_to(PAPERLESS_USER)

	def test_failed_save_restores_the_language_and_attributes_nothing(self):
		field_id = self._map("reference_no", "Reference", "string")
		self._set_paperless_value(field_id, "RE-from-paperless")
		saves = self._record_invoice_saves(error=frappe.ValidationError("rejected"))

		self._receive_in_english()

		self.assertTrue(saves)
		self.assertEqual(set(saves), {("Administrator", "de")})
		self.assertNotEqual(self.invoice.reload().reference_no, "RE-from-paperless")
		self.assertEqual(self.invoice.modified_by, "Administrator")
		self.assert_request_state_restored()

	def test_without_the_user_the_change_stays_with_administrator(self):
		self._start(patch.object(paperless_user, "PAPERLESS_USER", "missing@svan-paperless-bridge.invalid"))
		field_id = self._map("reference_no", "Reference", "string")
		self._set_paperless_value(field_id, "RE-from-paperless")
		saves = self._record_invoice_saves()

		self._receive_in_english()

		self.assertEqual(saves, [("Administrator", "en")])
		self.assertEqual(self.invoice.reload().reference_no, "RE-from-paperless")
		self.assert_attributed_to("Administrator")
		self.assertTrue(
			frappe.db.exists("SVAN Paperless Sync Log", {"title": ["like", "User 'Paperless NGX' missing%"]})
		)

	def assert_attributed_to(self, user):
		self.assertEqual(self.invoice.reload().modified_by, user)
		version = frappe.get_last_doc(
			"Version", filters={"ref_doctype": INVOICE_DOCTYPE, "docname": self.invoice.name}
		)
		self.assertEqual((version.owner, version.modified_by), (user, user))

	def assert_request_state_restored(self):
		self.assertEqual(frappe.session.user, "Administrator")
		self.assertEqual(frappe.local.lang, "en")

	def _receive_in_english(self):
		"""The webhook request carries no language: Frappe uses the system language."""
		self._start(patch.object(frappe.local, "lang", "en"))
		self._receive()

	def _record_invoice_saves(self, error=None, read_linked_party=False):
		"""User and language each save of the invoice runs with. A successful save writes a
		history entry, as Frappe does for a DocType with track_changes (the test invoice has none).
		"""
		saves = []
		save = Document.save

		def recording_save(doc, *args, **kwargs):
			if doc.doctype != INVOICE_DOCTYPE:
				return save(doc, *args, **kwargs)
			saves.append((frappe.session.user, frappe.local.lang))
			if read_linked_party and doc.party:
				frappe.get_doc(PARTY_DOCTYPE, doc.party).check_permission("read")
			if error:
				raise error
			result = save(doc, *args, **kwargs)
			self._write_version()
			return result

		self._start(patch.object(Document, "save", autospec=True, side_effect=recording_save))
		return saves

	def _write_version(self):
		return (
			frappe.get_doc(
				{
					"doctype": "Version",
					"ref_doctype": INVOICE_DOCTYPE,
					"docname": self.invoice.name,
					"data": "{}",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _apply_warning(self):
		return frappe.db.get_value(
			"SVAN Paperless Sync Log",
			{"source": "webhook_sync._apply_field_change"},
			"details",
			order_by="creation desc",
		)

	def _receive(self):
		with patch("frappe.get_request_header", return_value=WEBHOOK_SECRET):
			receive_update(document_id=self.document_id)

	def _document(self):
		return self.paperless.document(self.document_id)

	def _tags(self):
		return frappe.get_all(
			"Tag Link",
			filters={"document_type": INVOICE_DOCTYPE, "document_name": self.invoice.name},
			pluck="tag",
		)

	def _map(self, fieldname, label, data_type):
		field_id = self.paperless.create("custom_fields", self.name(label), data_type=data_type)
		frappe.get_doc(
			{
				"doctype": "SVAN Paperless Custom Field Mapping",
				"paperless_custom_field_id": field_id,
				"paperless_custom_field_name": self.name(label),
				"paperless_custom_field_type": data_type,
				"field_sources": [{"source_doctype": INVOICE_DOCTYPE, "source_fieldname": fieldname}],
			}
		).insert()
		return field_id

	def _set_paperless_value(self, field_id, value):
		self.paperless.patch_document(self.document_id, custom_fields=[{"field": field_id, "value": value}])
