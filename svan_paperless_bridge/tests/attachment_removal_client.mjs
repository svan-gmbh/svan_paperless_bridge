// Runs public/js/attachment_removal.js against a fake Frappe: node attachment_removal_client.mjs <script>
// Called by test_attachment_removal_client.py; exits non-zero on the first failure.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(process.argv[2], "utf8");
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

function fake_frappe(remove_attachment) {
  class Attachments {}
  if (remove_attachment)
    Attachments.prototype.remove_attachment = remove_attachment;
  const frappe = {
    server_calls: [],
    ui: { form: { Attachments } },
    boot: { svan_paperless_doctypes: ["Sales Order"] },
    call: async (opts) => {
      frappe.server_calls.push(opts.method.split(".").pop());
      return { message: { keep_originals: [], message: null } };
    },
    confirm: () => {},
  };
  vm.runInNewContext(source, { frappe, Promise });
  return frappe;
}

function form_attachments(frappe, frm) {
  const attachments = new frappe.ui.form.Attachments();
  attachments.frm = frm;
  return attachments;
}

const complete_form = (doctype) => ({
  doctype,
  docname: "DOC-1",
  sidebar: { reload_docinfo: () => {} },
});

function recording_original() {
  const removed = [];
  const original = function (fileid, callback) {
    removed.push(fileid);
  };
  return { original, removed };
}

const tests = {
  "missing method: nothing is overridden": () => {
    const frappe = fake_frappe(undefined);
    assert.equal(
      frappe.ui.form.Attachments.prototype.remove_attachment,
      undefined
    );
  },
  "other form of the method: Frappe's original stays": () => {
    const original = function (fileid) {};
    const frappe = fake_frappe(original);
    assert.equal(
      frappe.ui.form.Attachments.prototype.remove_attachment,
      original
    );
  },
  "unexpected state: Frappe's original is called": async () => {
    const { original, removed } = recording_original();
    const frappe = fake_frappe(original);
    form_attachments(frappe, {
      doctype: "Sales Order",
      docname: "DOC-1",
    }).remove_attachment("F1");
    await settle();
    assert.deepEqual(removed, ["F1"]);
    assert.deepEqual(frappe.server_calls, []);
  },
  "DocType without Paperless NGX: Frappe's original is called": async () => {
    const { original, removed } = recording_original();
    const frappe = fake_frappe(original);
    const attachments = form_attachments(frappe, complete_form("Note"));
    attachments.remove_attachment("F1");
    attachments.remove_attachment("F2");
    await settle();
    assert.deepEqual(removed, ["F1", "F2"]);
    assert.deepEqual(frappe.server_calls, []);
  },
  "whitelisted DocType: one check, one removal on the server": async () => {
    const { original, removed } = recording_original();
    const frappe = fake_frappe(original);
    const attachments = form_attachments(frappe, complete_form("Sales Order"));
    attachments.remove_attachment("F1");
    attachments.remove_attachment("F2");
    await settle();
    assert.deepEqual(removed, []);
    assert.deepEqual(frappe.server_calls, [
      "check_removal",
      "remove_attachments",
    ]);
  },
};

for (const [name, test] of Object.entries(tests)) {
  try {
    await test();
  } catch (error) {
    console.error(`FAILED: ${name}\n${error.stack}`);
    process.exit(1);
  }
}
