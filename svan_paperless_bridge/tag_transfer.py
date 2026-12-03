# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Paperless NGX calls of the tag reconciliation (business_tags.py)."""

import requests

BATCH_SIZE = 100

# bulk_edit rejects the whole call for one stale tag or one missing document.
STALE_TAGS = "stale_tags"
MISSING_DOCUMENTS = "missing_documents"


class TransferError(Exception):
	"""Paperless NGX answered unexpectedly; nothing can be concluded from it."""


def fetch_document_tags(document_ids, settings):
	"""{document ID: set of tag IDs} of the still existing documents among
	document_ids (int). A missing ID is deleted or in the trash.
	"""
	tags_by_document = {}
	for offset in range(0, len(document_ids), BATCH_SIZE):
		batch = [str(document_id) for document_id in document_ids[offset : offset + BATCH_SIZE]]
		payload = _get(
			settings, "/documents/", id__in=",".join(batch), fields="id,tags", page_size=BATCH_SIZE
		)
		listed = {document["id"]: set(document.get("tags") or []) for document in payload["results"]}
		# Paperless NGX ignores an unknown filter and lists all documents instead.
		if payload.get("next") or not {str(document_id) for document_id in listed} <= set(batch):
			raise TransferError(f"Listed other documents than requested: {sorted(listed)}")
		tags_by_document.update(listed)
	return tags_by_document


def fetch_inbox_tag_ids(settings):
	"""Inbox tags are a work state in Paperless NGX and never take part."""
	results = _get(settings, "/tags/", is_inbox_tag="true", fields="id,is_inbox_tag", page_size=BATCH_SIZE)
	# Checked per entry: an ignored filter would list every tag.
	return {tag["id"] for tag in results["results"] if tag.get("is_inbox_tag")}


def existing_tag_ids(tag_ids, settings):
	payload = _get(settings, "/tags/", id__in=",".join(map(str, tag_ids)), fields="id", page_size=BATCH_SIZE)
	return {tag["id"] for tag in payload["results"]} & set(tag_ids)


def modify_tags(document_ids, add, remove, settings):
	"""Add and remove tags on the documents in one call: Paperless NGX applies the
	delta itself, so changes made there in the meantime are kept. Returns None on
	success, STALE_TAGS or MISSING_DOCUMENTS; raises otherwise.
	"""
	response = requests.post(
		_url(settings, "/documents/bulk_edit/"),
		headers=_headers(settings),
		json={
			"documents": sorted(document_ids),
			"method": "modify_tags",
			"parameters": {"add_tags": sorted(add), "remove_tags": sorted(remove)},
		},
		timeout=settings.api_call_timeout or 30,
		verify=True,
	)
	if response.status_code == 200:
		return None
	if response.status_code == 400:
		errors = response.json()
		if "documents" in errors:
			return MISSING_DOCUMENTS
		if "tags" in str(errors.get("non_field_errors")):
			return STALE_TAGS
	raise TransferError(f"HTTP {response.status_code}: {response.text[:500]}")


def _get(settings, path, **params):
	response = requests.get(
		_url(settings, path),
		headers=_headers(settings),
		params=params,
		timeout=settings.api_call_timeout or 30,
		verify=True,
	)
	response.raise_for_status()
	return response.json()


def _url(settings, path):
	return settings.api_url.rstrip("/") + path


def _headers(settings):
	return {"Authorization": f"Token {settings.get_password('api_token', raise_exception=False)}"}
