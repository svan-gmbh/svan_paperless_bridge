# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

from frappe.gettext.translate import get_catalog
from frappe.tests import IntegrationTestCase

APP = "svan_paperless_bridge"


class TestGermanCatalog(IntegrationTestCase):
	def test_terms_of_the_zip_error_page_are_translated(self):
		"""Read from the app's own catalog: in the Desk, Frappe's would fill the gap."""
		catalog = get_catalog(APP, "de")
		for term, translation in {
			"Export as zip": "Als Zip-Datei exportieren",
			"File Manager": "Dateimanager",
		}.items():
			with self.subTest(term=term):
				self.assertEqual(catalog.get(term).string, translation)
