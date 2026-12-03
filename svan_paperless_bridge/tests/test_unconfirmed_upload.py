# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import time
from unittest.mock import patch

import frappe

from svan_paperless_bridge.paperless_sync import (
	_store_task_result,
	finalize_sync,
	poll_syncing_files,
	reserve_file_for_upload,
	sync_pending_files,
)
from svan_paperless_bridge.preview import is_preview_url
from svan_paperless_bridge.tests.paperless_test_case import SYNC_TIMEOUT_SECONDS, PaperlessTestCase, make_pdf

SYNC_LOG = "SVAN Paperless Sync Log"
# Well below the runtime limit, and below what waiting out every request would take.
STOPPED_RUN_SECONDS = 5
STOPPED_JOB_SECONDS = 10


class TestUnconfirmedUpload(PaperlessTestCase):
	"""The content of a file is only deleted once Paperless NGX confirms its document."""

	def setUp(self):
		super().setUp()
		self.settings.delete_physical_file = 1
		self.settings.save()
		self.invoice = self.make_invoice()
		self.contents = {}

	def attach(self, file_name):
		content = make_pdf()
		file_doc = self.attach_file(self.invoice, file_name=file_name, content=content)
		self.contents[file_doc.name] = content
		return file_doc

	def pending_file(self, file_name):
		with patch("svan_paperless_bridge.file_events.queue_immediate_sync"):
			file_doc = self.attach(file_name)
		file_doc.db_set("svan_paperless_sync_status", "pending")
		return file_doc

	def reserved_file(self):
		"""What query_uuid() leaves while it waits for Paperless NGX: "syncing", no UUID."""
		with patch("svan_paperless_bridge.file_events.queue_immediate_sync"):
			file_doc = self.attach("reserved.pdf")
		file_doc.db_set("svan_paperless_sync_status", "pending")
		self.assertTrue(reserve_file_for_upload(file_doc.name))
		return file_doc.reload()

	def uploaded_file(self):
		"""Its task is done, document and version ID are stored, the existence check is next."""
		file_doc = self.attach("uploaded.pdf")
		deadline = time.monotonic() + SYNC_TIMEOUT_SECONDS
		while not _store_task_result(file_doc.reload(), self.settings):
			self.assertLess(time.monotonic(), deadline, "Paperless NGX did not consume the upload")
			time.sleep(0.5)
		return file_doc.reload()

	def assert_content_kept(self, file_doc):
		file_doc.reload()
		self.assertEqual(file_doc.svan_paperless_sync_status, "syncing")
		self.assertFalse(is_preview_url(file_doc.file_url))
		# A fresh document: the inserted one still holds its content in memory.
		self.assertEqual(
			frappe.get_doc("File", file_doc.name).get_content(encodings=()), self.contents[file_doc.name]
		)

	def assert_pending_and_kept(self, file_doc):
		file_doc.reload()
		self.assertEqual(file_doc.svan_paperless_sync_status, "pending")
		self.assertFalse(file_doc.svan_paperless_uuid or file_doc.svan_paperless_document_id)
		self.assertFalse(is_preview_url(file_doc.file_url))
		self.assertEqual(
			frappe.get_doc("File", file_doc.name).get_content(encodings=()), self.contents[file_doc.name]
		)

	def assert_uploaded_once(self, file_doc):
		self.assertEqual(self.wait_for_sync(file_doc), "synced")
		self.assertEqual(self.paperless.get("/documents/", title__iexact=file_doc.file_name)["count"], 1)

	def logged(self, file_doc, title):
		return frappe.db.exists(SYNC_LOG, {"reference_file": file_doc.name, "title": ["like", title]})

	def test_poll_leaves_a_reservation_in_progress(self):
		file_doc = self.reserved_file()

		with self.paperless_hanging():
			poll_syncing_files(enforce_limits=False)
		self.assert_content_kept(file_doc)

		poll_syncing_files(enforce_limits=False)
		self.assert_content_kept(file_doc)
		self.assertFalse(file_doc.svan_paperless_version_id)

	def test_existence_check_without_answer_keeps_the_content(self):
		file_doc = self.uploaded_file()

		with self.paperless_hanging():
			poll_syncing_files(enforce_limits=False)

		self.assert_content_kept(file_doc)
		self.assertTrue(self.logged(file_doc, "Existence check in Paperless NGX failed (no answer)%"))
		self.assertEqual(self.wait_for_sync(file_doc), "synced")
		self.assertTrue(is_preview_url(file_doc.file_url))
		self.assertEqual(self.paperless.get("/documents/", title__iexact=file_doc.file_name)["count"], 1)

	def test_refused_connection_keeps_the_content(self):
		reserved = self.reserved_file()
		uploaded = self.uploaded_file()

		with self.paperless_unreachable():
			poll_syncing_files(enforce_limits=False)

		self.assert_content_kept(reserved)
		self.assert_content_kept(uploaded)
		self.assertEqual(self.wait_for_sync(uploaded), "synced")

	def test_finalize_without_document_id_keeps_the_content(self):
		file_doc = self.reserved_file()

		finalize_sync(file_doc, self.settings, delete_physical_file=True)

		self.assert_content_kept(file_doc)
		self.assertTrue(self.logged(file_doc, "No Paperless NGX document or version ID%"))

	def test_run_stops_at_the_first_request_without_answer(self):
		# Its document is looked through before every upload.
		self.synced_file(self.invoice, file_name="earlier.pdf")
		waiting = [self.pending_file(f"waiting-{number}.pdf") for number in range(4)]

		with self.paperless_hanging():
			started = time.monotonic()
			sync_pending_files()
			self.assertLess(time.monotonic() - started, STOPPED_RUN_SECONDS)

		for file_doc in waiting:
			self.assert_pending_and_kept(file_doc)
		started_transfers = frappe.db.count(
			SYNC_LOG,
			{"reference_file": ["in", [f.name for f in waiting]], "title": "File transfer starting..."},
		)
		self.assertEqual(started_transfers, 1)

		sync_pending_files(enforce_limits=False)
		for file_doc in waiting:
			self.assert_uploaded_once(file_doc)

	def test_immediate_job_stops_at_the_first_request_without_answer(self):
		self.synced_file(self.invoice, file_name="earlier.pdf")

		with self.paperless_hanging():
			started = time.monotonic()
			file_doc = self.attach("new.pdf")
			self.assertLess(time.monotonic() - started, STOPPED_JOB_SECONDS)

		self.assert_pending_and_kept(file_doc)
		self.assertTrue(self.logged(file_doc, "Paperless NGX does not answer%"))
		sync_pending_files(enforce_limits=False)
		self.assert_uploaded_once(file_doc)
