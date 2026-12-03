# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

import shutil
import subprocess
from pathlib import Path

import frappe
from frappe.tests import UnitTestCase

HARNESS = Path(__file__).with_name("attachment_removal_client.mjs")


class TestAttachmentRemovalClient(UnitTestCase):
	def test_falls_back_to_frappe_whenever_something_is_unexpected(self):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		script = frappe.get_app_path("svan_paperless_bridge", "public", "js", "attachment_removal.js")

		result = subprocess.run([node, HARNESS, script], capture_output=True, text=True, timeout=60)

		self.assertEqual(result.returncode, 0, result.stderr)

	def test_frappe_still_removes_attachments_the_way_the_override_expects(self):
		"""Fails after a Frappe update that changes what attachment_removal.js overrides."""
		path = ("public", "js", "frappe", "form", "sidebar", "attachments.js")
		source = Path(frappe.get_app_path("frappe", *path)).read_text()

		self.assertIn("frappe.ui.form.Attachments = class Attachments", source)
		self.assertRegex(source, r"\n\tremove_attachment\(fileid, callback\) \{")
		self.assertIn("to_be_removed.forEach((attachment) => me.remove_attachment(attachment.name));", source)
