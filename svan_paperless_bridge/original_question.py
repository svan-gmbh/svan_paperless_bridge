# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Paperless NGX can delete an original version only together with all versions. While
other files hold versions of it, deleting the original's file asks the user first; the
question names where those files hang.
"""

import frappe
from frappe import _
from frappe.utils import escape_html

from svan_paperless_bridge.file_versions import is_version_file

MAX_PLACES = 3

VERSION_FIELDS = [
	"name",
	"file_name",
	"attached_to_doctype",
	"attached_to_name",
	"svan_paperless_document_id",
	"svan_paperless_version_id",
]


def other_files_of_document(file_doc, excluded_names=()):
	"""The other files holding a version of file_doc's document, also on other business documents."""
	return frappe.get_all(
		"File",
		filters={
			"svan_paperless_document_id": str(file_doc.svan_paperless_document_id),
			"name": ["not in", [file_doc.name, *excluded_names]],
			"svan_paperless_sync_status": ["!=", "deleted"],
		},
		fields=VERSION_FIELDS,
	)


def versions_only(files):
	return [f for f in files if is_version_file(f)]


def question(file_doc, versions):
	return _(
		"Paperless NGX cannot delete the original version of '{0}' on its own while other versions of it "
		"are attached: {1}. Delete only the file in ERPNext? The original stays in Paperless NGX."
	).format(escape_html(file_doc.file_name), _places(file_doc, versions))


def _places(file_doc, versions):
	"""At most MAX_PLACES places, the business document of file_doc first."""
	names_by_place = {}
	for version in versions:
		place = (version.attached_to_doctype, version.attached_to_name)
		names_by_place.setdefault(place, set()).add(version.file_name)

	places = []
	here = names_by_place.pop((file_doc.attached_to_doctype, file_doc.attached_to_name), None)
	if here:
		places.append(_("here ({0})").format(escape_html(", ".join(sorted(here)))))
	places += [f"{_(doctype)} {escape_html(name)}" for doctype, name in sorted(names_by_place)]

	shown = ", ".join(places[:MAX_PLACES])
	if len(places) > MAX_PLACES:
		return _("{0} and {1} more").format(shown, len(places) - MAX_PLACES)
	return shown
