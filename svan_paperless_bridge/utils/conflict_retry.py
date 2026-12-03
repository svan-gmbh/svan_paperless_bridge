# Copyright (c) 2026, SVAN GmbH
# License: gpl-3.0

"""Another process changing the same rows ends a transaction: a deadlock, a lock wait
timeout, or MariaDB's "Record has changed since last read" (`innodb_snapshot_isolation`)
for a row read before waiting for its lock. A fresh transaction usually succeeds.
"""

import frappe

MAX_ATTEMPTS = 3
CONFLICTS = (frappe.QueryDeadlockError, frappe.QueryTimeoutError)
SAVEPOINT = "svan_paperless_attempt"


def retry_on_conflict(work, attempts=MAX_ATTEMPTS):
	"""Run work() in a fresh transaction, again after a conflict, at most `attempts` times;
	the last conflict is raised, any other error at once. Commits what the caller did before.
	work must be safe to repeat; it should lock before it reads what it changes.
	"""
	for attempt in range(1, attempts + 1):
		frappe.db.commit()
		frappe.db.savepoint(SAVEPOINT)
		try:
			return work()
		except CONFLICTS:
			undo_attempt(SAVEPOINT)
			if attempt == attempts:
				raise


def undo_attempt(savepoint):
	"""What a rollback does, but only back to savepoint: what was committed before stays
	(and in tests, where nothing is committed, the test data stays).
	"""
	frappe.db.before_commit.reset()
	frappe.db.after_commit.reset()
	try:
		frappe.db.rollback(save_point=savepoint)
	except Exception:
		# A deadlock makes MariaDB roll back the whole transaction, savepoint included.
		# It started after the last commit, so this undoes exactly the attempt.
		frappe.db.rollback()
		return
	frappe.db.after_rollback.run()
