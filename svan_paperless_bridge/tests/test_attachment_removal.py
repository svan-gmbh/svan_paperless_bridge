# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from svan_paperless_bridge import paperless_delete
from svan_paperless_bridge.archive import is_archived
from svan_paperless_bridge.attachment_removal import (
	SAVEPOINT,
	check_removal,
	extend_bootinfo,
	remove_attachments,
)
from svan_paperless_bridge.document_access import set_my_paperless_api_token
from svan_paperless_bridge.original_question import question
from svan_paperless_bridge.paperless_delete import PaperlessOriginalHasVersionsError
from svan_paperless_bridge.paperless_sync import sync_metadata_updates
from svan_paperless_bridge.tests.paperless_test_case import (
	INVOICE_DOCTYPE,
	SETTINGS,
	UNREACHABLE_API_URL,
	PaperlessTestCase,
	custom_field_values,
)
from svan_paperless_bridge.tests.reference_test_case import ReferenceTestCase

SYNC_LOG = "SVAN Paperless Sync Log"


class TestQuestion(UnitTestCase):
	def setUp(self):
		self.original = frappe._dict(file_name="scan.pdf", attached_to_doctype="Note", attached_to_name="A")

	def test_files_here_come_first(self):
		message = question(self.original, [self._file("B", "scan.pdf"), self._file("A", "v2.pdf")])

		self.assertIn("attached: here (v2.pdf), Note B.", message)

	def test_at_most_three_places_are_named(self):
		versions = [self._file(name, "scan.pdf") for name in "BCDEF"]

		self.assertIn("attached: Note B, Note C, Note D and 2 more.", question(self.original, versions))

	def test_names_are_escaped(self):
		self.assertIn("&lt;b&gt;", question(self.original, [self._file("<b>", "scan.pdf")]))

	def _file(self, attached_to_name, file_name):
		return frappe._dict(
			file_name=file_name, attached_to_doctype="Note", attached_to_name=attached_to_name
		)


class AttachmentRemovalTestCase(PaperlessTestCase):
	"""An original and a version of the same name on one invoice."""

	def setUp(self):
		super().setUp()
		self.invoice = self.make_invoice()
		self.original = self.synced_file(self.invoice)
		self.version = self.same_named_version()
		self.document_id = self.original.svan_paperless_document_id

	def same_named_version(self):
		"""Next to an offloaded original Frappe keeps the plain name; here the content stays on disk."""
		version = self.synced_file(self.invoice)
		version.db_set("file_name", self.original.file_name)
		return version

	def check(self, *files):
		return check_removal(INVOICE_DOCTYPE, self.invoice.name, self._names(files))

	def remove(self, *files, keep=None):
		"""What the sidebar X does after the user confirmed."""
		if keep is None:
			keep = self.check(*files)["keep_originals"]
		remove_attachments(INVOICE_DOCTYPE, self.invoice.name, self._names(files), frappe.as_json(keep))

	def move_to_other_invoice(self, file_doc):
		"""Like a document from before the 1:1 rule, attached to two invoices."""
		self.other_invoice = self.make_invoice()
		frappe.db.set_value("File", file_doc.name, "attached_to_name", self.other_invoice.name)

	def version_ids(self):
		return {str(v["id"]) for v in self.paperless.document(self.document_id)["versions"]}

	def attachments(self):
		return frappe.get_all(
			"File", filters={"attached_to_doctype": INVOICE_DOCTYPE, "attached_to_name": self.invoice.name}
		)

	def assert_versions_go_first(self):
		with patch.object(frappe, "delete_doc", wraps=frappe.delete_doc) as delete_doc:
			self.remove(self.original, self.version)

		deleted = [c.args[1] for c in delete_doc.call_args_list if c.args[0] == "File"]
		self.assertEqual(deleted[:2], [self.version.name, self.original.name])

	def assert_nothing_deleted(self):
		self.assertTrue(frappe.db.exists("File", self.original.name))
		self.assertTrue(frappe.db.exists("File", self.version.name))
		self.assertEqual(len(self.version_ids()), 2)

	def _names(self, files):
		return frappe.as_json([f.name for f in files])


class TestAttachmentRemoval(AttachmentRemovalTestCase):
	def test_all_files_here_leave_nothing_and_trash_the_document(self):
		self.assertEqual(self.check(self.original, self.version)["keep_originals"], [])

		self.remove(self.original, self.version)

		self.assertEqual(self.attachments(), [])
		self.assertIsNone(self.paperless.document(self.document_id))
		self.assertIn(self.document_id, self.paperless.trashed_ids())

	def test_versions_go_before_the_original(self):
		self.assert_versions_go_first()

	def test_original_on_other_invoice_deletes_only_the_versions_here(self):
		self.move_to_other_invoice(self.original)

		self.assertEqual(self.check(self.version)["keep_originals"], [])
		self.remove(self.version)

		self.assertEqual(self.version_ids(), {self.document_id})
		self.assertTrue(frappe.db.exists("File", self.original.name))

	def test_version_on_other_invoice_asks_before_anything_is_deleted(self):
		third = self.same_named_version()
		self.move_to_other_invoice(third)

		check = self.check(self.original, self.version)

		self.assertEqual(check["keep_originals"], [self.original.name])
		self.assertIn(self.other_invoice.name, check["message"])
		self.assertTrue(frappe.db.exists("File", self.original.name))
		self.assertTrue(frappe.db.exists("File", self.version.name))
		self.assertEqual(len(self.version_ids()), 3)

	def test_confirmed_removal_keeps_the_original_and_the_other_version(self):
		third = self.same_named_version()
		self.move_to_other_invoice(third)

		self.remove(self.original, self.version)

		self.assertEqual(self.attachments(), [])
		self.assertEqual(self.version_ids(), {self.document_id, third.svan_paperless_version_id})

	def test_missing_answer_is_rejected(self):
		third = self.same_named_version()
		self.move_to_other_invoice(third)

		self.assertRaises(frappe.ValidationError, self.remove, self.original, self.version, keep=[])
		self.assertTrue(frappe.db.exists("File", self.version.name))
		self.assertEqual(len(self.version_ids()), 3)

	def test_answer_for_a_changed_situation_is_rejected(self):
		self.assertRaises(
			frappe.ValidationError, self.remove, self.original, self.version, keep=[self.original.name]
		)
		self.assert_nothing_deleted()

	def test_file_of_other_name_is_rejected(self):
		other = self.synced_file(self.invoice, file_name="other.pdf")

		self.assertRaises(frappe.ValidationError, self.remove, self.original, self.version, other)
		self.assert_nothing_deleted()

	def test_file_of_other_invoice_is_rejected(self):
		self.move_to_other_invoice(self.version)

		self.assertRaises(frappe.ValidationError, self.remove, self.original, self.version)
		self.assert_nothing_deleted()

	def test_user_without_permission_is_rejected(self):
		frappe.set_user(self.make_user())
		self.addCleanup(frappe.set_user, "Administrator")

		self.assertRaises(frappe.PermissionError, self.remove, self.original, self.version, keep=[])
		frappe.set_user("Administrator")
		self.assert_nothing_deleted()

	def test_unreachable_paperless_deletes_nothing(self):
		with self.paperless_unreachable():
			self.assertRaises(frappe.ValidationError, self.check, self.original, self.version)
			self.assertRaises(frappe.ValidationError, self.remove, self.original, self.version, keep=[])

		self.assert_nothing_deleted()

	def test_paperless_failing_after_the_first_file_stops_the_rest(self):
		real_delete_doc = frappe.delete_doc

		def paperless_gone_before_original(doctype, name, *args, **kwargs):
			if name == self.original.name:
				frappe.db.set_single_value(SETTINGS, "api_url", UNREACHABLE_API_URL)
			return real_delete_doc(doctype, name, *args, **kwargs)

		with patch.object(frappe, "delete_doc", side_effect=paperless_gone_before_original):
			with self.assertRaises(frappe.ValidationError) as stopped:
				self.remove(self.original, self.version, keep=[])

		self.assertIn("Not deleted:", str(stopped.exception))
		self.assertFalse(frappe.db.exists("File", self.version.name))
		self.assertTrue(frappe.db.exists("File", self.original.name))
		self.assertEqual(self.version_ids(), {self.document_id})
		self.assertTrue(
			frappe.db.exists(
				SYNC_LOG, {"reference_file": self.original.name, "title": "Removal of attachments stopped"}
			)
		)

	def test_single_original_question_names_the_places(self):
		third = self.same_named_version()
		self.move_to_other_invoice(third)

		with self.assertRaises(PaperlessOriginalHasVersionsError) as asked:
			frappe.delete_doc("File", self.original.name)

		self.assertIn(self.other_invoice.name, str(asked.exception))

	def test_whitelisted_doctypes_reach_the_client(self):
		bootinfo = frappe._dict()

		extend_bootinfo(bootinfo)

		self.assertEqual(bootinfo.svan_paperless_doctypes, [INVOICE_DOCTYPE])


class TestAttachmentRemovalWithArchive(AttachmentRemovalTestCase):
	def setUp(self):
		super().setUp()
		self.settings.archive_deleted_files = 1
		self.settings.save()

	def test_all_files_here_leave_nothing_and_archive_the_document(self):
		self.remove(self.original, self.version)

		self.assertEqual(self.attachments(), [])
		document = self.paperless.document(self.document_id)
		self.assertTrue(is_archived(document["title"]))
		self.assertTrue(all(is_archived(v["version_label"]) for v in document["versions"]))

	def test_versions_go_before_the_original(self):
		self.assert_versions_go_first()

	def test_version_on_other_invoice_needs_no_question(self):
		third = self.same_named_version()
		self.move_to_other_invoice(third)

		self.assertEqual(self.check(self.original, self.version)["keep_originals"], [])

	def test_transaction_lost_mid_run_stops_with_a_report(self):
		"""A deadlock with a job fired by the version's mark: MariaDB rolls back the whole
		transaction, savepoint included.
		"""
		real_delete_doc = frappe.delete_doc
		real_rollback = frappe.db.rollback
		full_rollbacks = []

		def deadlock_on_original(doctype, name, *args, **kwargs):
			if name == self.original.name:
				frappe.db.release_savepoint(SAVEPOINT)
				raise frappe.QueryDeadlockError("Deadlock found when trying to get lock")
			return real_delete_doc(doctype, name, *args, **kwargs)

		def rollback(*, save_point=None, chain=False):
			if save_point:
				return real_rollback(save_point=save_point)
			# Done by MariaDB already; here it would discard the test's data.
			full_rollbacks.append(True)
			frappe.db.after_rollback.run()

		with (
			patch.object(frappe, "delete_doc", side_effect=deadlock_on_original),
			patch.object(frappe.local.db, "rollback", side_effect=rollback),
			self.assertRaises(frappe.ValidationError) as stopped,
		):
			self.remove(self.original, self.version)

		self.assertTrue(full_rollbacks)
		self.assertIn("Not deleted:", str(stopped.exception))
		self.assertIn("at the same moment", str(stopped.exception))
		self.assertFalse(frappe.db.exists("File", self.version.name))
		self.assertTrue(frappe.db.exists("File", self.original.name))
		log = frappe.get_all(
			SYNC_LOG,
			filters={"reference_file": self.original.name, "title": "Removal of attachments stopped"},
			pluck="details",
		)
		self.assertIn("QueryDeadlockError", log[0])


class TestAttachmentRemovalPermissions(AttachmentRemovalTestCase):
	def test_paperless_permission_is_checked_before_the_question(self):
		third = self.same_named_version()
		self.move_to_other_invoice(third)
		self.settings.enforce_document_permissions = 1
		self.settings.save()
		paperless_user_id, paperless_token = self.paperless.create_user()
		self.paperless.patch_document(
			self.document_id,
			set_permissions={
				"view": {"users": [paperless_user_id], "groups": []},
				"change": {"users": [paperless_user_id], "groups": []},
			},
		)
		# Administrator may delete the files; only Paperless NGX refuses the user's token.
		set_my_paperless_api_token(paperless_token)
		self._start(patch.object(paperless_delete, "_is_privileged_deletion_context", return_value=False))

		self.assertRaises(frappe.PermissionError, self.check, self.original, self.version)


class TestRemainingFilesKeepTheirBusinessDocument(ReferenceTestCase):
	"""A document whose reference still names the invoice the files leave."""

	def setUp(self):
		super().setUp()
		self.invoice = self.make_invoice()
		self.other = self.make_invoice()
		self.original = self.synced_file(self.invoice)
		self.document_id = self.original.svan_paperless_document_id

	def test_confirmed_removal_leaves_the_other_version_where_it_is(self):
		version = self.same_named_version()
		elsewhere = self.same_named_version()
		elsewhere.db_set("attached_to_name", self.other.name)
		self.assertEqual(self.reference(), self.invoice.name)
		names = frappe.as_json([self.original.name, version.name])

		keep = check_removal(INVOICE_DOCTYPE, self.invoice.name, names)["keep_originals"]
		remove_attachments(INVOICE_DOCTYPE, self.invoice.name, names, frappe.as_json(keep))

		self.assert_stays_with_other_invoice(elsewhere)

	def test_deleting_a_shared_legacy_file_leaves_the_other_where_it_is(self):
		legacy = self.synced_file(self.other, file_name="other.pdf")
		legacy.db_set(
			{"svan_paperless_document_id": self.document_id, "svan_paperless_version_id": self.document_id}
		)

		frappe.delete_doc("File", self.original.name)

		self.assert_stays_with_other_invoice(legacy)

	def test_removing_the_versions_leaves_the_original_on_the_other_invoice(self):
		version = self.same_named_version()
		self.original.db_set("attached_to_name", self.other.name)

		self.remove_here(version)

		self.assert_stays_with_other_invoice(self.original)

	def test_archived_files_leave_the_version_on_the_other_invoice(self):
		self.settings.archive_deleted_files = 1
		self.settings.save()
		version = self.same_named_version()
		elsewhere = self.same_named_version()
		elsewhere.db_set("attached_to_name", self.other.name)

		self.remove_here(self.original, version)

		self.assert_stays_with_other_invoice(elsewhere)

	def test_files_still_here_keep_the_reference(self):
		version = self.same_named_version()
		elsewhere = self.same_named_version()
		elsewhere.db_set("attached_to_name", self.other.name)
		# Renamed past the hooks, the name sync would flag it and push its invoice as reference.
		elsewhere.db_set("svan_paperless_synced_name", elsewhere.file_name)

		frappe.delete_doc("File", version.name)

		self.assertFalse(elsewhere.reload().svan_paperless_needs_update)
		self.webhook(self.document_id)
		sync_metadata_updates(enforce_limits=False)
		self.assertEqual(self.reference(), self.invoice.name)
		self.assertEqual(elsewhere.reload().attached_to_name, self.other.name)
		self.assertEqual(self.original.reload().attached_to_name, self.invoice.name)

	def remove_here(self, *files):
		names = frappe.as_json([f.name for f in files])
		keep = check_removal(INVOICE_DOCTYPE, self.invoice.name, names)["keep_originals"]
		remove_attachments(INVOICE_DOCTYPE, self.invoice.name, names, frappe.as_json(keep))

	def assert_stays_with_other_invoice(self, file_doc):
		self.webhook(self.document_id)
		self.assertEqual(file_doc.reload().attached_to_name, self.other.name)

		sync_metadata_updates(enforce_limits=False)

		self.assertEqual(self.reference(), self.other.name)
		self.webhook(self.document_id)
		self.assertEqual(file_doc.reload().attached_to_name, self.other.name)

	def same_named_version(self):
		version = self.synced_file(self.invoice)
		version.db_set("file_name", self.original.file_name)
		return version

	def reference(self):
		values = custom_field_values(self.paperless.document(self.document_id))
		return next((v["value"] for v in values if v["field"] == self.field_id()), None)
