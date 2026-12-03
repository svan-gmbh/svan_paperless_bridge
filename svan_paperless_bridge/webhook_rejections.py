# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Rejected webhook calls in the sync log. The webhook needs no login, so a flood of
calls with a wrong or missing secret must not fill the log: per reason group, the first
rejection opens a window of WINDOW_SECONDS and writes one entry; every further rejection
in it only counts in the Redis cache and writes the new count into that entry with one
UPDATE. The total is in the log at once, no job has to sum up afterwards.
"""

import frappe

from svan_paperless_bridge.utils.sync_log import log_sync_event

WRONG_SECRET = "wrong secret"
MISSING_SECRET = "no secret"
NOT_CONFIGURED = "no secret configured"

WINDOW_SECONDS = 60
# Longer than the window: a call counted just before it closed still finds its entry.
COUNTER_SECONDS = 3600
CACHE_KEY = "svan_paperless_webhook_rejections"
SOURCE = "webhook_sync.receive_update"
SYNC_LOG = "SVAN Paperless Sync Log"
COUNT_PATH = "$.rejected_calls"

GROUPS = {
	"secret": ("Webhook rejected - wrong or missing secret", (WRONG_SECRET, MISSING_SECRET)),
	"configuration": ("Webhook rejected - no secret configured in ERPNext", (NOT_CONFIGURED,)),
}


def log_rejection(settings, reason):
	"""Count one rejected call. Commits: the rejection that follows rolls back."""
	group = next(name for name, (_title, reasons) in GROUPS.items() if reason in reasons)
	window = RejectionWindow(group, settings)
	try:
		window.count(reason)
	except Exception:
		# Without the cache every call gets an entry of its own, as before.
		frappe.log_error(
			title="SVAN Paperless: webhook rejection not counted", message=frappe.get_traceback()
		)
		window.write_entry({reason: 1})
	frappe.db.commit()


class RejectionWindow:
	def __init__(self, group, settings):
		self.group = group
		self.settings = settings
		self.title, self.reasons = GROUPS[group]
		self.cache = frappe.cache()

	def count(self, reason, retry=True):
		token, opened = self._window()
		counts = self._increment(token, reason)
		entry_key = self._key(token, "entry")
		if opened:
			name = self.write_entry(counts)
			if not name:
				return
			self.cache.set(entry_key, name, ex=COUNTER_SECONDS)
			# Calls counted while the entry was written found no entry yet.
			counts = self._counts(token)
		else:
			name = self.cache.get(entry_key)
			if not name:
				# The call that opened the window writes this count as well.
				return
			name = name.decode()
		if self._update(name, counts) or not retry or frappe.db.exists(SYNC_LOG, name):
			return
		# The entry is gone (deleted, rolled back): a new window starts with this call.
		self.cache.delete(self._key("window"))
		self.count(reason, retry=False)

	def write_entry(self, counts):
		return log_sync_event(None, self.settings, "Warn", SOURCE, self._title(counts), self._details(counts))

	def _window(self):
		key = self._key("window")
		token = frappe.generate_hash(length=12)
		if self.cache.set(key, token, nx=True, ex=WINDOW_SECONDS):
			return token, True
		existing = self.cache.get(key)
		if existing is None:
			# Closed just now.
			return self._window()
		return existing.decode(), False

	def _increment(self, token, reason):
		key = self._key(token, reason)
		pipe = self.cache.pipeline()
		pipe.incr(key)
		pipe.expire(key, COUNTER_SECONDS)
		pipe.mget(self._counter_keys(token))
		return self._as_counts(pipe.execute()[-1])

	def _counts(self, token):
		return self._as_counts(self.cache.mget(self._counter_keys(token)))

	def _update(self, name, counts):
		"""One statement, so a flood never holds the row longer than that. Only a higher
		count is written: concurrent calls may arrive in any order.
		"""
		total = sum(counts.values())
		frappe.db.sql(
			"""
			UPDATE `tabSVAN Paperless Sync Log`
			SET title = %(title)s, details = %(details)s,
				context = JSON_SET(IFNULL(context, '{}'), %(path)s, %(total)s)
			WHERE name = %(name)s
				AND IFNULL(CAST(JSON_VALUE(context, %(path)s) AS UNSIGNED), 0) < %(total)s
			""",
			{
				"title": self._title(counts),
				"details": self._details(counts),
				"path": COUNT_PATH,
				"total": total,
				"name": name,
			},
		)
		return frappe.db._cursor.rowcount == 1

	def _title(self, counts):
		total = sum(counts.values())
		return f"{self.title} ({total} call{'' if total == 1 else 's'})"

	def _details(self, counts):
		by_reason = ", ".join(f"{reason}: {count}" for reason, count in counts.items())
		return (
			f"Rejected calls: {sum(counts.values())} ({by_reason}), the last at "
			f"{frappe.utils.now_datetime():%Y-%m-%d %H:%M:%S}.\n"
			f"This entry counts the rejected calls of {WINDOW_SECONDS} s from its time; "
			"the next one after that starts a new entry. The secret sent is never logged."
		)

	def _counter_keys(self, token):
		return [self._key(token, reason) for reason in self.reasons]

	def _as_counts(self, values):
		return {reason: int(value or 0) for reason, value in zip(self.reasons, values, strict=True)}

	def _key(self, *parts):
		return self.cache.make_key(":".join((CACHE_KEY, self.group, *parts)))
