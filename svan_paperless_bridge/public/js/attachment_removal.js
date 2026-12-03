// Copyright (c) 2026, SVAN GmbH
// License: gpl-3.0

// Frappe's sidebar X calls remove_attachment(fileid, callback) once per attachment of the
// name, in one go, each a request of its own. For DocTypes synced with Paperless NGX the
// calls are collected, checked and, after asking if needed, handed to ONE server request,
// which runs to its end even if the window is closed. Anything unexpected (other DocTypes,
// a Frappe update changing the method) leaves Frappe's own behaviour in place.
(() => {
	const Attachments = frappe.ui && frappe.ui.form && frappe.ui.form.Attachments;
	const frappe_remove_attachment = Attachments && Attachments.prototype.remove_attachment;
	if (typeof frappe_remove_attachment !== "function" || frappe_remove_attachment.length !== 2) {
		return;
	}

	Attachments.prototype.remove_attachment = function (fileid, callback) {
		if (!takes_over(this, fileid)) {
			return frappe_remove_attachment.call(this, fileid, callback);
		}
		if (!this.svan_pending_removals) {
			this.svan_pending_removals = [];
			Promise.resolve().then(() => remove_together(this));
		}
		this.svan_pending_removals.push({ fileid, callback });
	};

	function takes_over(attachments, fileid) {
		const frm = attachments.frm;
		return Boolean(
			fileid &&
				frm &&
				frm.doctype &&
				frm.docname &&
				frm.sidebar &&
				typeof frm.sidebar.reload_docinfo === "function" &&
				((frappe.boot && frappe.boot.svan_paperless_doctypes) || []).includes(frm.doctype)
		);
	}

	async function remove_together(attachments) {
		const removals = attachments.svan_pending_removals;
		delete attachments.svan_pending_removals;
		const frm = attachments.frm;
		const args = {
			doctype: frm.doctype,
			docname: frm.docname,
			file_names: removals.map((r) => r.fileid),
		};
		try {
			const check = (
				await frappe.call({
					method: "svan_paperless_bridge.attachment_removal.check_removal",
					args,
				})
			).message;
			if (check.keep_originals.length && !(await confirmed(check.message))) return;

			await frappe.call({
				method: "svan_paperless_bridge.attachment_removal.remove_attachments",
				args: { ...args, keep_originals: check.keep_originals },
				freeze: true,
			});
			removals.forEach((r) => r.callback && r.callback());
		} catch (e) {
			// Frappe has shown the server's message.
		}
		frm.sidebar.reload_docinfo();
	}

	function confirmed(message) {
		return new Promise((resolve) => {
			frappe.confirm(
				message,
				() => resolve(true),
				() => resolve(false)
			);
		});
	}
})();
