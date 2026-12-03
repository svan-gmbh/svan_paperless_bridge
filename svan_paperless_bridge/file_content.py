# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Content of offloaded files for Frappe's server-side readers (ZIP export, email
attachments). Frappe's File.get_content() opens file_url as a local path, which the
preview route is not.
"""

import filetype
import frappe
import requests
from frappe import _
from frappe.core.api.file import zip_files as frappe_zip_files
from frappe.core.doctype.file.file import FILE_ENCODING_OPTIONS, OLE_FILE_SIGNATURE

from svan_paperless_bridge.document_access import PaperlessNoAnswerError, check_paperless_document_access
from svan_paperless_bridge.file_versions import own_version_id
from svan_paperless_bridge.preview import file_name_in_preview_url, is_preview_url, mark_document_gone

SETTINGS = "SVAN Paperless Settings"


class ContentUnavailableError(frappe.ValidationError):
	http_status_code = 503


class ContentGoneError(frappe.ValidationError):
	http_status_code = 404


class ContentPermissionError(frappe.PermissionError):
	pass


CONTENT_ERRORS = (ContentUnavailableError, ContentGoneError, ContentPermissionError)


class PaperlessFile:
	"""Extends File (hooks.extend_doctype_class)."""

	def get_content(self, encodings=None):
		if self.get("content") or not is_preview_url(self.file_url):
			return super().get_content(encodings)
		self._content = _decode(OffloadedContent(self).download(), encodings)
		return self._content


@frappe.whitelist()
def zip_files(files: str):
	"""Frappe's "Export as zip" posts a form in the Desk window, where a thrown error
	only shows Frappe's generic "Server Error" page. This one shows the reason.
	"""
	try:
		frappe_zip_files(files)
	except CONTENT_ERRORS as error:
		frappe.clear_messages()
		frappe.respond_as_web_page(
			_("Export as zip"),
			frappe.utils.escape_html(str(error)),
			http_status_code=error.http_status_code,
			primary_action="/desk/file",
			primary_label=_("File Manager"),
		)


def check_email_attachment(file_doc):
	"""File before_insert. The email composer copies each attachment to the
	Communication in the sender's request; the queue sends later as Administrator,
	so the sender's access is checked here.
	"""
	if file_doc.attached_to_doctype == "Communication" and is_preview_url(file_doc.file_url):
		OffloadedContent(file_doc).check_access()


def download_original(settings, document_id, version_id):
	"""The original (not the archived PDF) of a version. Without a version Paperless
	NGX serves the newest one. Raises on a request error.
	"""
	token = settings.get_password("api_token", raise_exception=False)
	return requests.get(
		settings.api_url.rstrip("/") + f"/documents/{document_id}/download/",
		params={"original": "true", "version": version_id or document_id},
		headers={"Authorization": f"Token {token}"},
		timeout=settings.api_call_timeout or 30,
		verify=True,
	)


class OffloadedContent:
	"""Content of an offloaded File, or of a copy that points at its preview route
	(email attachment, amend): the copy has no document of its own, the File named in
	the route holds it.
	"""

	def __init__(self, file_doc):
		self.file_doc = file_doc
		self.settings = frappe.get_cached_doc(SETTINGS)
		self.source = self._source()

	def download(self):
		# A background job (the email queue) runs as Administrator, not as the user
		# who triggered it; check_email_attachment() checked the sender.
		if getattr(frappe.local, "job", None) is None:
			self.check_access()

		try:
			response = download_original(
				self.settings, self.source.svan_paperless_document_id, own_version_id(self.source)
			)
		except Exception:
			frappe.log_error(title="Paperless NGX content: request failed", message=frappe.get_traceback())
			self._unreachable()

		if response.status_code == 404:
			mark_document_gone(self.source, self.settings, "file_content", response.text)
			self._throw(_("{0} no longer exists in Paperless NGX."), ContentGoneError)

		if response.status_code != 200:
			frappe.log_error(
				title=f"Paperless NGX content: HTTP {response.status_code}", message=response.text
			)
			frappe.throw(
				_("Paperless NGX responded with status {0}, so {1} could not be loaded.").format(
					response.status_code, self.file_doc.file_name
				),
				ContentUnavailableError,
			)

		return response.content

	def check_access(self):
		"""The current user's access, by the rules of the preview (preview.stream).
		Still fail-closed, but without an answer from Paperless NGX the user is told
		it cannot be reached, not that permission is missing.
		"""
		if frappe.has_permission("File", "read", doc=self.source) and self._paperless_allows():
			return
		self._throw(
			_(
				"You do not have permission for the Paperless NGX document of {0}, so it cannot be exported or sent."
			),
			ContentPermissionError,
		)

	def _paperless_allows(self):
		if not self.source.is_private:
			return True
		try:
			return check_paperless_document_access(self.source, self.settings)
		except PaperlessNoAnswerError:
			frappe.log_error(
				title="Paperless NGX permission check: no answer", message=frappe.get_traceback()
			)
			self._unreachable()

	def _source(self):
		if self.file_doc.get("svan_paperless_document_id"):
			return self.file_doc
		name = file_name_in_preview_url(self.file_doc.file_url)
		source = frappe.get_doc("File", name) if name and frappe.db.exists("File", name) else None
		if not (source and source.svan_paperless_document_id):
			self._throw(_("{0} is not linked to Paperless NGX."), ContentGoneError)
		return source

	def _unreachable(self):
		self._throw(
			_("Paperless NGX cannot be reached, so {0} could not be loaded. Please try again later."),
			ContentUnavailableError,
		)

	def _throw(self, message, exc):
		frappe.throw(message.format(self.file_doc.file_name), exc)


def _decode(content, encodings):
	"""As File.get_content(): text comes back as str, with encodings=() always as bytes."""
	if encodings is None:
		encodings = FILE_ENCODING_OPTIONS
	if filetype.guess(content) or content.startswith(OLE_FILE_SIGNATURE):
		return content
	for encoding in encodings:
		try:
			return content.decode(encoding)
		except UnicodeDecodeError:
			continue
	return content
