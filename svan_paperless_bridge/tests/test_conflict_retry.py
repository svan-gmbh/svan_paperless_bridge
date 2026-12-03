# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Developer regression tests, derived from the code: retry_on_conflict, also against a
second real database connection. No Paperless NGX needed.
"""

import threading
import time
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from svan_paperless_bridge.file_versions import lock_attachments
from svan_paperless_bridge.name_sync import lock_files
from svan_paperless_bridge.utils.conflict_retry import MAX_ATTEMPTS, retry_on_conflict

DOCTYPE = "ToDo"
HOLD_SECONDS = 1.5


class TestRetryOnConflict(IntegrationTestCase):
	def setUp(self):
		patcher = patch.object(frappe.local.db, "commit")
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(frappe.db.rollback)

	def failing(self, error, times):
		calls = []

		def work():
			calls.append(frappe.get_doc({"doctype": DOCTYPE, "description": "attempt"}).insert().name)
			if len(calls) <= times:
				raise error
			return "done"

		return work, calls

	def test_conflict_undone_and_tried_again(self):
		work, calls = self.failing(frappe.QueryDeadlockError("deadlock"), times=2)

		self.assertEqual(retry_on_conflict(work), "done")

		self.assertEqual(len(calls), 3)
		self.assertEqual([n for n in calls if frappe.db.exists(DOCTYPE, n)], calls[-1:])

	def test_last_conflict_raised(self):
		work, calls = self.failing(frappe.QueryTimeoutError("lock wait timeout"), times=99)

		with self.assertRaises(frappe.QueryTimeoutError):
			retry_on_conflict(work)

		self.assertEqual(len(calls), MAX_ATTEMPTS)

	def test_other_error_raised_at_once(self):
		work, calls = self.failing(frappe.ValidationError("no"), times=99)

		with self.assertRaises(frappe.ValidationError):
			retry_on_conflict(work)

		self.assertEqual(len(calls), 1)


class TestRetryAgainstAnotherConnection(IntegrationTestCase):
	"""Real commits: the other connection must see the rows. Cleaned up afterwards."""

	def setUp(self):
		self.todo = frappe.get_doc({"doctype": DOCTYPE, "description": "conflict retry test"}).insert()
		self.document_id = f"conflict-retry-{self.todo.name}"
		frappe.db.sql(
			"""insert into tabFile (name, file_name, attached_to_doctype, attached_to_name,
			svan_paperless_document_id, creation, modified) values (%s, %s, %s, %s, %s, now(), now())""",
			(
				frappe.generate_hash(length=10),
				"conflict-retry.txt",
				DOCTYPE,
				self.todo.name,
				self.document_id,
			),
		)
		frappe.db.commit()
		self.addCleanup(self._remove)

	def _remove(self):
		frappe.db.rollback()
		frappe.db.delete("File", {"attached_to_doctype": DOCTYPE, "attached_to_name": self.todo.name})
		frappe.delete_doc(DOCTYPE, self.todo.name, force=True)
		frappe.db.commit()

	def other_connection(self, lock, change):
		"""Lock as given, change the rows, commit after a moment - in its own connection."""
		locked = threading.Event()
		site, sites_path = frappe.local.site, frappe.local.sites_path

		def run():
			frappe.init(site, sites_path=sites_path)
			frappe.connect()
			try:
				lock()
				locked.set()
				time.sleep(HOLD_SECONDS)
				change()
				frappe.db.commit()
			finally:
				frappe.destroy()

		thread = threading.Thread(target=run)
		thread.start()
		locked.wait(10)
		self.addCleanup(thread.join)
		return thread

	def attempts_of_locking_after_a_read(self):
		attempts = []

		def work():
			attempts.append(1)
			return lock_attachments(DOCTYPE, self.todo.name)

		frappe.db.exists(DOCTYPE, self.todo.name)  # a read before: the snapshot that went stale
		retry_on_conflict(work)
		return attempts

	def test_lock_after_a_read_waits_for_a_changing_process(self):
		"""Without the commit first: "Record has changed since last read" (1020)."""
		self.other_connection(
			lambda: lock_attachments(DOCTYPE, self.todo.name),
			lambda: frappe.db.sql(
				"update tabFile set svan_paperless_synced_business_tags = '[1]' where attached_to_name = %s",
				self.todo.name,
			),
		)

		self.assertEqual(self.attempts_of_locking_after_a_read(), [1])

	def test_deadlock_with_a_deletion_locking_by_document_is_tried_again(self):
		"""The deletion locks by document ID, then needs the attachment index (1213)."""
		self.other_connection(
			lambda: lock_files(self.document_id),
			lambda: frappe.db.sql("delete from tabFile where attached_to_name = %s", self.todo.name),
		)

		attempts = []

		def work():
			attempts.append(1)
			return lock_attachments(DOCTYPE, self.todo.name)

		retry_on_conflict(work)

		self.assertLessEqual(len(attempts), MAX_ATTEMPTS)
