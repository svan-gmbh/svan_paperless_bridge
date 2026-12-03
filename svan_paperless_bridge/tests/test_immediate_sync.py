# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

from unittest.mock import patch

from svan_paperless_bridge.file_events import IMMEDIATE_SYNC_JOB, queue_immediate_sync
from svan_paperless_bridge.paperless_sync import attempt_immediate_sync, sync_pending_files
from svan_paperless_bridge.tests.paperless_test_case import PaperlessTestCase


class TestImmediateSync(PaperlessTestCase):
	def setUp(self):
		super().setUp()
		self.invoice = self.make_invoice()

	def attach_without_job(self, **kwargs):
		with patch("svan_paperless_bridge.file_events.queue_immediate_sync"):
			return self.attach_file(self.invoice, **kwargs)

	def documents_named(self, file_doc):
		return self.paperless.get("/documents/", title__iexact=file_doc.file_name)["count"]

	def test_attaching_queues_the_upload_for_after_the_commit(self):
		with (
			patch("svan_paperless_bridge.file_events.queue_immediate_sync", side_effect=queue_immediate_sync),
			patch("frappe.enqueue") as enqueue,
		):
			file_doc = self.attach_file(self.invoice)

		jobs = [call for call in enqueue.call_args_list if call.args[:1] == (IMMEDIATE_SYNC_JOB,)]
		self.assertEqual(len(jobs), 1)
		self.assertEqual(
			jobs[0].kwargs, {"queue": "short", "enqueue_after_commit": True, "file_name": file_doc.name}
		)
		file_doc.reload()
		self.assertFalse(file_doc.svan_paperless_sync_status)
		self.assertFalse(file_doc.svan_paperless_uuid)

	def test_file_of_other_doctype_queues_nothing(self):
		with patch("svan_paperless_bridge.file_events.queue_immediate_sync") as queue:
			self.attach_file(self.make_party("Party"))

		queue.assert_not_called()

	def test_job_uploads_the_file_once(self):
		file_doc = self.attach_without_job()

		attempt_immediate_sync(file_doc.name)
		sync_pending_files(enforce_limits=False)

		self.assertEqual(self.wait_for_sync(file_doc), "synced")
		self.assertEqual(self.documents_named(file_doc), 1)

	def test_job_leaves_a_file_reserved_by_the_scheduled_run(self):
		file_doc = self.attach_without_job()
		file_doc.db_set("svan_paperless_sync_status", "syncing")

		attempt_immediate_sync(file_doc.name)

		file_doc.reload()
		self.assertEqual(file_doc.svan_paperless_sync_status, "syncing")
		self.assertFalse(file_doc.svan_paperless_uuid)

	def test_job_uploads_a_file_the_scheduled_run_classified_first(self):
		file_doc = self.attach_without_job()
		file_doc.db_set("svan_paperless_sync_status", "pending")

		attempt_immediate_sync(file_doc.name)

		self.assertTrue(file_doc.reload().svan_paperless_uuid)
		sync_pending_files(enforce_limits=False)
		self.assertEqual(self.wait_for_sync(file_doc), "synced")
		self.assertEqual(self.documents_named(file_doc), 1)

	def test_unreachable_paperless_leaves_the_file_to_the_scheduled_run(self):
		with self.paperless_unreachable():
			file_doc = self.attach_file(self.invoice)

		file_doc.reload()
		self.assertEqual(file_doc.svan_paperless_sync_status, "pending")
		self.assertFalse(file_doc.svan_paperless_uuid)
		self.assertEqual(self.run_sync(file_doc), "synced")
		self.assertEqual(self.documents_named(file_doc), 1)
