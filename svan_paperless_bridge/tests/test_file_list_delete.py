# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import json
from unittest.mock import patch

import frappe

from svan_paperless_bridge import attachment_removal, file_list_delete
from svan_paperless_bridge.archive import is_archived
from svan_paperless_bridge.tests.paperless_test_case import SETTINGS, PaperlessTestCase

DELETE_ITEMS = "frappe.desk.reportview.delete_items"


class TestFileListDelete(PaperlessTestCase):
	"""Several files selected in the File list and deleted together."""

	def setUp(self):
		super().setUp()
		frappe.db.set_single_value(SETTINGS, "archive_deleted_files", 1)
		self.invoice = self.make_invoice()

	def synced_files(self, count):
		return [self.synced_file(self.invoice, file_name=f"list-{number}.pdf") for number in range(count)]

	def delete_from_list(self, files, doctype="File"):
		"""What the list's Actions > Delete calls, through the app's override if any."""
		method = (frappe.get_hooks("override_whitelisted_methods").get(DELETE_ITEMS) or [DELETE_ITEMS])[-1]
		form = frappe._dict(doctype=doctype, items=json.dumps([f.name for f in files]))
		with patch.object(frappe.local, "form_dict", form):
			return frappe.get_attr(method)()

	def held_by_concurrent_jobs(self):
		"""Each deletion starts jobs that lock the business document's files for a moment:
		a lock without waiting fails until someone waits for them.
		"""
		held = [True]
		get_value = frappe.db.get_value

		def locking_get_value(*args, **kwargs):
			if kwargs.get("for_update") and kwargs.get("wait") is False and held[0]:
				raise frappe.QueryTimeoutError("Lock wait timeout exceeded")
			return get_value(*args, **kwargs)

		lock_attachments = attachment_removal.lock_attachments

		def waiting_lock(*args, **kwargs):
			held[0] = False
			return lock_attachments(*args, **kwargs)

		self._start(patch.object(frappe.local.db, "get_value", side_effect=locking_get_value))
		self._start(patch.object(attachment_removal, "lock_attachments", side_effect=waiting_lock))
		frappe.local.db.commit.side_effect = lambda *args, **kwargs: held.__setitem__(0, True)

	def bulk_messages(self, messages, title):
		return [call.args[0] for call in messages.call_args_list if call.kwargs.get("title") == title]

	def test_files_wait_for_the_jobs_of_their_neighbours(self):
		files = self.synced_files(4)
		document_ids = [f.svan_paperless_document_id for f in files]
		self.held_by_concurrent_jobs()

		self.assertEqual(self.delete_from_list(files), [])

		self.assertFalse([f for f in files if frappe.db.exists("File", f.name)])
		for document_id in document_ids:
			self.assertTrue(is_archived(self.paperless.document(document_id)["title"]))

	def test_conflict_while_deleting_is_tried_again(self):
		files = self.synced_files(2)
		self.conflicts((frappe, "delete_doc"), 1)

		self.assertEqual(self.delete_from_list(files), [])
		self.assertFalse([f for f in files if frappe.db.exists("File", f.name)])

	def test_file_still_uploading_is_refused_with_its_reason_and_the_rest_deleted(self):
		files = self.synced_files(2)
		with patch("svan_paperless_bridge.file_events.queue_immediate_sync"):
			uploading = self.attach_file(self.invoice, file_name="uploading.pdf")
		uploading.db_set({"svan_paperless_sync_status": "syncing", "svan_paperless_uuid": "task-in-progress"})

		with patch("frappe.msgprint", wraps=frappe.msgprint) as messages:
			self.assertEqual(self.delete_from_list([*files, uploading]), [uploading.name])

		self.assertFalse([f for f in files if frappe.db.exists("File", f.name)])
		(message,) = self.bulk_messages(messages, "Bulk Operation Failed")
		self.assertIn("currently being synced", message)
		self.assertIn("The other files were deleted.", message)
		self.assertNotIn("modified by another user", message)

	def test_unreachable_paperless_deletes_nothing(self):
		files = self.synced_files(2)

		with self.paperless_unreachable():
			self.assertRaisesRegex(frappe.ValidationError, "cannot be reached", self.delete_from_list, files)

		self.assertEqual([f for f in files if frappe.db.exists("File", f.name)], files)

	def test_more_than_ten_files_are_deleted_in_a_job_of_this_app(self):
		party = self.make_party("Not whitelisted")
		files = [
			self.attach_file(party, file_name=f"many-{number}.txt", content=b"x") for number in range(11)
		]

		def run_now(method, queue=None, **kwargs):
			# Only this job; the ones Frappe's delete_doc enqueues are not what is tested.
			if method == file_list_delete.DELETE_JOB:
				return frappe.get_attr(method)(**kwargs)

		with patch("frappe.enqueue", side_effect=run_now) as enqueue:
			self.assertIsNone(self.delete_from_list(files))

		jobs = [(call.args[0], call.kwargs.get("queue")) for call in enqueue.call_args_list]
		self.assertIn((file_list_delete.DELETE_JOB, "long"), jobs)
		self.assertFalse([f for f in files if frappe.db.exists("File", f.name)])

	def test_other_doctypes_go_to_frappe(self):
		party = self.make_party("Deleted from its list")

		with patch.object(file_list_delete, "frappe_delete_items", return_value=[]) as frappe_delete:
			self.delete_from_list([party], doctype=party.doctype)

		frappe_delete.assert_called_once()
