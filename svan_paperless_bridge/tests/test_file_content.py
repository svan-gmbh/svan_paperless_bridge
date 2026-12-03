# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import json
import zipfile
from io import BytesIO
from unittest.mock import patch

import frappe
from frappe.core.doctype.communication.email import add_attachments
from frappe.core.doctype.file.file import File
from frappe.email.doctype.email_queue.email_queue import SendMailContext
from frappe.permissions import add_permission

from svan_paperless_bridge.document_access import set_my_paperless_api_token
from svan_paperless_bridge.file_content import (
	ContentGoneError,
	ContentPermissionError,
	ContentUnavailableError,
	zip_files,
)
from svan_paperless_bridge.preview import is_preview_url
from svan_paperless_bridge.tests.paperless_test_case import INVOICE_DOCTYPE, PaperlessTestCase, make_pdf

ROLE = "Svan Test Invoice Reader"


def legacy_text():
	"""Text in Windows-1252, which arrives changed if decoded and encoded again; the
	marker keeps the checksum unique.
	"""
	return f"Größe {frappe.generate_hash()}\r\n".encode("windows-1252")


class OffloadedContentTestCase(PaperlessTestCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(_reset_response)
		self.settings.delete_physical_file = 1
		self.settings.save()
		self.invoice = self.make_invoice()
		self.content = make_pdf()
		self.file_doc = self.offloaded_file(self.content)

	def offloaded_file(self, content, **kwargs):
		file_doc = self.synced_file(self.invoice, content=content, **kwargs)
		self.assertTrue(is_preview_url(file_doc.reload().file_url))
		return file_doc

	def email_copy(self, file_doc):
		"""What the email composer does with a selected attachment."""
		communication = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_medium": "Email",
				"subject": "Offloaded attachment",
				"reference_doctype": INVOICE_DOCTYPE,
				"reference_name": self.invoice.name,
			}
		).insert(ignore_permissions=True)
		add_attachments(communication.name, [file_doc.name])
		return frappe.get_last_doc(
			"File", filters={"attached_to_doctype": "Communication", "attached_to_name": communication.name}
		)

	def content_of(self, file_doc):
		return frappe.get_doc("File", file_doc.name).get_content()


class TestOffloadedContent(OffloadedContentTestCase):
	def test_content_comes_from_paperless(self):
		self.assertEqual(self.content_of(self.file_doc), self.content)

	def test_content_is_not_decoded_without_encodings(self):
		# As in File.get_content(): () means bytes, only None the default encodings.
		content = legacy_text()
		file_doc = self.offloaded_file(content, file_name="legacy.txt")

		self.assertEqual(frappe.get_doc("File", file_doc.name).get_content(encodings=()), content)
		self.assertEqual(self.content_of(file_doc), content.decode("windows-1250"))

	def test_amend_copy_is_uploaded_byte_for_byte(self):
		content = legacy_text()
		original = self.offloaded_file(content, file_name="legacy.txt")
		invoice = self.make_invoice()
		# As Document.copy_attachments_from_amended_from().
		copy = frappe.get_doc(
			{
				"doctype": "File",
				"file_url": original.file_url,
				"file_name": original.file_name,
				"attached_to_doctype": invoice.doctype,
				"attached_to_name": invoice.name,
				"is_private": original.is_private,
			}
		).insert()

		self.assertEqual(self.run_sync(copy), "synced")

		self.assertNotEqual(copy.svan_paperless_document_id, original.svan_paperless_document_id)
		self.assertEqual(self.paperless.original(copy.svan_paperless_document_id), content)

	def test_zip_holds_offloaded_and_local_files(self):
		local = self.attach_file(self.invoice, file_name="local.csv", content=b"a,b\n")
		self.assertFalse(is_preview_url(local.file_url))

		archive = zipfile.ZipFile(BytesIO(File.zip_files([self.file_doc.name, local.name])))

		self.assertEqual(archive.read(self.file_doc.file_name), self.content)
		self.assertEqual(archive.read(local.file_name), b"a,b\n")

	def test_each_version_yields_its_own_content(self):
		version_content = make_pdf()
		version = self.offloaded_file(version_content)
		self.assertEqual(version.svan_paperless_document_id, self.file_doc.svan_paperless_document_id)

		self.assertEqual(self.content_of(self.file_doc), self.content)
		self.assertEqual(self.content_of(version), version_content)

	def test_email_copy_yields_content_of_its_source(self):
		version_content = make_pdf()
		version = self.offloaded_file(version_content)
		copy = self.email_copy(self.file_doc)
		self.assertFalse(copy.svan_paperless_document_id)

		queue = frappe.get_doc({"doctype": "Email Queue", "attachments": json.dumps([{"fid": copy.name}])})
		attachments = SendMailContext(queue).attachments

		self.assertEqual(attachments[0]["fcontent"], self.content)
		self.assertEqual(self.content_of(self.email_copy(version)), version_content)

	def test_unreachable_paperless_is_reported(self):
		with self.paperless_unreachable(), patch("frappe.log_error"):
			self.assertRaises(ContentUnavailableError, self.content_of, self.file_doc)

			zip_files(json.dumps([self.file_doc.name]))

		self.assertEqual(frappe.response["type"], "page")
		self.assertEqual(frappe.response["http_status_code"], 503)
		self.assertIn(self.file_doc.file_name, frappe.local.message)

	def test_document_gone_in_paperless_breaks_file(self):
		copy = self.email_copy(self.file_doc)
		self.paperless.delete_document(self.file_doc.svan_paperless_document_id)

		self.assertRaises(ContentGoneError, self.content_of, copy)
		self.assertEqual(self.file_doc.reload().svan_paperless_sync_status, "broken")


class TestOffloadedContentAccess(OffloadedContentTestCase):
	"""A user who may read invoices, with Paperless permissions enforced."""

	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.clear_cache, doctype=INVOICE_DOCTYPE)
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert(
			ignore_if_duplicate=True
		)
		add_permission(INVOICE_DOCTYPE, ROLE)
		self.user = self.make_user()
		frappe.get_doc("User", self.user).add_roles(ROLE)
		self.settings.enforce_document_permissions = 1
		self.settings.save()
		self.paperless_user_id, self.paperless_token = self.paperless.create_user()

	def grant_paperless_access(self):
		set_my_paperless_api_token(self.paperless_token)
		self.paperless.patch_document(
			self.file_doc.svan_paperless_document_id,
			set_permissions={"view": {"users": [self.paperless_user_id], "groups": []}},
		)

	def test_zip_is_refused_without_paperless_access(self):
		frappe.set_user(self.user)

		self.assertRaises(ContentPermissionError, self.content_of, self.file_doc)
		zip_files(json.dumps([self.file_doc.name]))

		self.assertEqual(frappe.response["type"], "page")
		self.assertEqual(frappe.response["http_status_code"], 403)

	def test_zip_is_refused_when_paperless_denies(self):
		frappe.set_user(self.user)
		set_my_paperless_api_token(self.paperless_token)

		self.assertRaises(ContentPermissionError, self.content_of, self.file_doc)

	def test_permission_check_without_answer_reports_paperless_unreachable(self):
		frappe.set_user(self.user)
		self.grant_paperless_access()

		with self.paperless_unreachable(), patch("frappe.log_error"):
			self.assertRaises(ContentUnavailableError, self.content_of, self.file_doc)
			self.assertRaises(ContentUnavailableError, self.email_copy, self.file_doc)
			zip_files(json.dumps([self.file_doc.name]))

		self.assertEqual(frappe.response["http_status_code"], 503)

	def test_zip_is_allowed_with_paperless_access(self):
		frappe.set_user(self.user)
		self.grant_paperless_access()

		self.assertEqual(self.content_of(self.file_doc), self.content)

	def test_email_attachment_is_refused_without_paperless_access(self):
		frappe.set_user(self.user)

		self.assertRaises(ContentPermissionError, self.email_copy, self.file_doc)

	def test_email_attachment_is_allowed_with_paperless_access(self):
		frappe.set_user(self.user)
		self.grant_paperless_access()

		self.assertEqual(self.content_of(self.email_copy(self.file_doc)), self.content)

	def test_background_job_reads_without_user_check(self):
		# Administrator has no Paperless token: refused in a request, read by the email queue.
		self.assertRaises(ContentPermissionError, self.content_of, self.file_doc)

		with patch.object(frappe.local, "job", frappe._dict(user="Administrator"), create=True):
			self.assertEqual(self.content_of(self.file_doc), self.content)


def _reset_response():
	frappe.local.response = frappe._dict({"docs": []})
	frappe.local.message = None
