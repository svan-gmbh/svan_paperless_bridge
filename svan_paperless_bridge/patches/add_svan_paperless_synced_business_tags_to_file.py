"""Add File.svan_paperless_synced_business_tags, the baseline of the tag
reconciliation (business_tags.py). It stays empty, i.e. never reconciled: the
comparison job reconciles every business document once, also one whose documents
carry no tag. That first run takes all tags of the business document as added in
ERPNext, so nothing is lost. Existing tags in Paperless NGX keep their matching.
"""

import frappe

from svan_paperless_bridge.business_tags import BASELINE_FIELD
from svan_paperless_bridge.custom_fields import create_svan_paperless_custom_fields
from svan_paperless_bridge.utils.patch_helpers import tracert


def execute():
	tracert(f"START {__file__}")

	if frappe.db.get_value("Custom Field", {"dt": "File", "fieldname": BASELINE_FIELD}):
		tracert(f"File.{BASELINE_FIELD} exists already")
	create_svan_paperless_custom_fields()
	tracert("Custom fields created/updated")

	tracert(f"END {__file__}")
