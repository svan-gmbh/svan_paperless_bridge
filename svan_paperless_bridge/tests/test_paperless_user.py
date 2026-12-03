# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

from unittest.mock import MagicMock, patch

import frappe
from frappe.auth import LoginManager
from frappe.utils.password import update_password

from svan_paperless_bridge.paperless_user import PAPERLESS_USER, ensure_paperless_user
from svan_paperless_bridge.tests.paperless_test_case import PaperlessTestCase


class TestPaperlessUser(PaperlessTestCase):
	def setUp(self):
		super().setUp()
		ensure_paperless_user()

	def log_in(self, password):
		login = LoginManager.__new__(LoginManager)
		# No lockout counting for the address the tests run from.
		with patch("frappe.auth.get_login_attempt_tracker", return_value=MagicMock()):
			login.authenticate(user=PAPERLESS_USER, pwd=password)

	def test_user_has_no_privileged_role(self):
		user = frappe.get_doc("User", PAPERLESS_USER)

		self.assertEqual(user.full_name, "Paperless NGX")
		self.assertEqual(user.language, "de")
		self.assertFalse(user.enabled)
		self.assertFalse({"Administrator", "System Manager"} & set(frappe.get_roles(PAPERLESS_USER)))

	def test_user_cannot_log_in(self):
		self.assertRaises(frappe.AuthenticationError, self.log_in, "")

		# Even with a password someone gave it, it stays disabled.
		update_password(PAPERLESS_USER, "t52-Passwort-2026!")
		self.assertRaises(frappe.AuthenticationError, self.log_in, "t52-Passwort-2026!")

	def test_existing_user_is_left_as_it_is(self):
		frappe.db.set_value("User", PAPERLESS_USER, "language", "en")

		ensure_paperless_user()

		self.assertEqual(frappe.db.get_value("User", PAPERLESS_USER, "language"), "en")
		self.assertEqual(frappe.db.count("User", {"name": PAPERLESS_USER}), 1)
