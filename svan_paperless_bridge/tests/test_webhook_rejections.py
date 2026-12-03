# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import json
from unittest.mock import patch

import frappe

from svan_paperless_bridge.tests.paperless_test_case import SETTINGS, WEBHOOK_SECRET, PaperlessTestCase
from svan_paperless_bridge.webhook_rejections import CACHE_KEY, COUNT_PATH, SYNC_LOG
from svan_paperless_bridge.webhook_sync import _verify_webhook_secret, receive_update


class TestWebhookRejections(PaperlessTestCase):
	"""A flood of rejected calls gives one sync log entry per minute, which counts them."""

	def setUp(self):
		super().setUp()
		# Redis is not rolled back with the test.
		self.addCleanup(self.close_windows)
		self.close_windows()

	def close_windows(self):
		frappe.cache().delete_keys(CACHE_KEY)

	def call(self, secret, times=1):
		for _ in range(times):
			with patch("frappe.get_request_header", return_value=secret):
				self.assertRaises(frappe.PermissionError, receive_update, document_id=1)

	def entries(self, title="Webhook rejected - wrong or missing secret%"):
		return frappe.get_all(
			SYNC_LOG,
			filters={"title": ["like", title]},
			fields=["name", "title", "details", "context"],
			order_by="creation asc",
		)

	def counted(self, entry):
		return json.loads(entry.context)[COUNT_PATH.removeprefix("$.")]

	def test_flood_of_wrong_secrets_gives_one_entry_with_the_count(self):
		self.call("guessed", times=25)

		entries = self.entries()
		self.assertEqual(len(entries), 1)
		self.assertEqual(self.counted(entries[0]), 25)
		self.assertIn("(25 calls)", entries[0].title)

	def test_wrong_and_missing_secret_are_counted_apart_in_one_entry(self):
		self.call("guessed", times=3)
		self.call(None, times=2)

		(entry,) = self.entries()
		self.assertEqual(self.counted(entry), 5)
		self.assertIn("wrong secret: 3, no secret: 2", entry.details)

	def test_next_window_starts_a_new_entry_and_the_counts_add_up(self):
		self.call("guessed", times=4)
		# What the expiry after a minute does.
		self.close_windows()
		self.call("guessed", times=6)

		self.assertEqual([self.counted(entry) for entry in self.entries()], [4, 6])

	def test_deleted_entry_starts_a_new_window(self):
		self.call("guessed", times=2)
		frappe.db.delete(SYNC_LOG, {"name": self.entries()[0].name})

		self.call("guessed")

		(entry,) = self.entries()
		self.assertEqual(self.counted(entry), 1)

	def test_missing_configuration_has_a_window_of_its_own(self):
		frappe.db.set_single_value(SETTINGS, "webhook_secret", "")
		self.call(WEBHOOK_SECRET, times=3)

		(entry,) = self.entries("Webhook rejected - no secret configured in ERPNext%")
		self.assertEqual(self.counted(entry), 3)
		self.assertFalse(self.entries())

	def test_valid_call_is_not_counted(self):
		self.call("guessed", times=2)

		with patch("frappe.get_request_header", return_value=WEBHOOK_SECRET):
			_verify_webhook_secret(frappe.get_single(SETTINGS))

		self.assertEqual(self.counted(self.entries()[0]), 2)
