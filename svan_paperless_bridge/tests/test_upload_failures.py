# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import time
from unittest.mock import patch

import frappe

from svan_paperless_bridge import paperless_sync
from svan_paperless_bridge.tests.paperless_test_case import SYNC_TIMEOUT_SECONDS, PaperlessTestCase

SYNC_LOG = "SVAN Paperless Sync Log"


class TestUploadFailures(PaperlessTestCase):
	"""Whatever fails after a file is reserved for its upload, it ends up in Paperless NGX
	exactly once and never stays "syncing" without UUID.
	"""

	def setUp(self):
		super().setUp()
		self.invoice = self.make_invoice(party=self.make_party("ACME Ltd").name)

	def uploaded_uuid(self):
		return frappe.db.get_value("File", {"attached_to_name": self.invoice.name}, "svan_paperless_uuid")

	def logged(self, file_doc, title):
		return frappe.db.exists(SYNC_LOG, {"reference_file": file_doc.name, "title": ["like", title]})

	def documents_named(self, file_doc):
		return self.paperless.get("/documents/", title__iexact=file_doc.file_name)["count"]

	def fail_once(self, name):
		"""The first call of paperless_sync.<name> raises, later ones do their work."""
		real = getattr(paperless_sync, name)
		calls = []

		def side_effect(*args, **kwargs):
			calls.append(args)
			if len(calls) == 1:
				raise RuntimeError(f"{name} failed")
			return real(*args, **kwargs)

		self._start(patch.object(paperless_sync, name, side_effect=side_effect))
		# The Error Log (MyISAM) would outlive the test's rollback.
		self._start(patch("frappe.log_error"))

	def assert_released(self, file_doc):
		file_doc.reload()
		self.assertEqual(file_doc.svan_paperless_sync_status, "pending")
		self.assertFalse(file_doc.svan_paperless_uuid or file_doc.svan_paperless_document_id)
		self.assertTrue(self.logged(file_doc, "Unexpected error during the transfer%"))

	def assert_uploaded_once(self, file_doc):
		self.assertEqual(self.run_sync(file_doc), "synced")
		self.assertTrue(file_doc.reload().svan_paperless_document_id)
		self.assertEqual(self.documents_named(file_doc), 1)

	def test_conflict_on_the_mapping_timestamps_keeps_the_uuid(self):
		touches = self.conflicts((paperless_sync, "_touch_mappings_last_synced"), 1)
		commits = []
		frappe.local.db.commit.side_effect = lambda *args, **kwargs: commits.append(
			(bool(self.uploaded_uuid()), len(touches))
		)

		file_doc = self.attach_file(self.invoice)

		self.assertTrue(file_doc.reload().svan_paperless_uuid)
		self.assertEqual(len(touches), 1)
		# The UUID was committed before the timestamps were touched.
		self.assertIn((True, 0), commits)
		self.assertTrue(self.logged(file_doc, "last_synced of the mappings not updated%"))
		self.assertEqual(self.wait_for_sync(file_doc), "synced")
		self.assertEqual(self.documents_named(file_doc), 1)

	def test_error_after_the_upload_releases_the_file_and_its_document_is_taken_over(self):
		self.fail_once("save_uuid")

		file_doc = self.attach_file(self.invoice)

		self.assert_released(file_doc)
		self.wait_until_consumed(file_doc)
		self.assert_uploaded_once(file_doc)

	def test_error_before_the_upload_releases_the_file(self):
		self.fail_once("_resolve_upload_metadata")

		file_doc = self.attach_file(self.invoice)

		self.assert_released(file_doc)
		self.assertEqual(self.documents_named(file_doc), 0)
		self.assert_uploaded_once(file_doc)

	def test_failed_immediate_job_is_in_the_sync_log(self):
		self.fail_once("_classify_as_pending")

		file_doc = self.attach_file(self.invoice)

		self.assertTrue(self.logged(file_doc, "Immediate attempt on creation failed%"))
		self.assert_uploaded_once(file_doc)

	def wait_until_consumed(self, file_doc):
		"""The orphaned upload has to be a document before its checksum can be found."""
		deadline = time.monotonic() + SYNC_TIMEOUT_SECONDS
		while not self.documents_named(file_doc):
			self.assertLess(time.monotonic(), deadline, "Paperless NGX did not consume the upload")
			time.sleep(0.5)
