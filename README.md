# SVAN Paperless NGX Bridge for ERPNext

[Deutsche Version](README.de.md)

Connects the file attachments of your ERPNext records with the document management system [Paperless-ngx](https://docs.paperless-ngx.com/).

You decide which DocTypes take part, any of them: sales invoices, purchase orders, projects, customers, or a DocType of your own. Their attachments are filed in Paperless NGX automatically. Tags, correspondent, document type and custom fields come from the record the file is attached to. Later changes on either side are carried over to the other. The file stays available in ERPNext and opens as usual. The app is built for ERPNext but does not require it: it also runs on a plain Frappe site.

## What it does

- **Automatic filing:** attachments of the chosen DocTypes and file types are uploaded to Paperless NGX together with the metadata of their record. Tags, correspondents, document types and custom fields missing in Paperless NGX are created there.
- **Metadata in both directions:** changes to tags, party and mapped fields are sent to Paperless NGX. Changes made in Paperless NGX are applied in ERPNext if the mapping is marked *Bidirectional*. Document type and import reference are never written back to the record; changing them in Paperless NGX moves the file instead (see the import below). Party and custom field values taken over via the webhook are saved in the name of the user *Paperless NGX*, so the record's history shows where they came from. Tags and file names from Paperless NGX and changes made by the five-minute runs (e.g. a renamed correspondent) appear as *Administrator*.
- **Tags of a record = tags of all its documents:** a tag added or removed on the record in ERPNext goes to every document of the record. A tag added or removed on one document in Paperless NGX changes only the record, never the other documents. So documents may carry different tags. When a document leaves the record (deleted, archived, detached or moved to another record), its tags leave the record too, unless another document carries them. When the last document leaves, the record keeps its tags. A new document keeps the tags Paperless NGX gives it and gets only the record's tags no document carries yet. A tag mapping with *Bidirectional* switched off keeps the ERPNext state on every document. Inbox tags of Paperless NGX and the import tag never take part. Tags the app creates in Paperless NGX get the matching *None*, so Paperless NGX does not assign them to new documents by itself; existing tags keep their matching. The first runs after updating to this behaviour check the tags of every record once; with very many records this spreads over several runs.
- **Less disk space:** after the upload the file content can be removed from the site. Opening the file then fetches it from Paperless NGX, with an optional check of the user's Paperless NGX permissions. Downloading several files as ZIP and email attachments fetch it as well; attaching it to an email checks the sender's permission the same way.
- **One document per file:** identical files are not merged in Paperless NGX. The File form lists files with identical content in its sidebar section *Duplicates*.
- **Versions:** a file attached again to the same record under the same name becomes a new version of the existing Paperless NGX document. Frappe may append six characters to the name, e.g. `invoiced3f6ee.pdf`. A version added in Paperless NGX is attached to the record as well.
- **File names:** the name of the original file is the document title in Paperless NGX, and every file name is the label of its version. Renaming one side renames the other. A title without extension keeps the file's extension.
- **Import from Paperless NGX (optional):** a document created in Paperless NGX that carries the document type and the reference (e.g. the order number) of a record is attached to it. If document type or reference are changed in Paperless NGX later, the file moves to the matching record. If none matches, the file is removed from ERPNext and the document stays in Paperless NGX.
- **Archive instead of deletion (default):** deleting a file in ERPNext deletes nothing in Paperless NGX. The version label gets ` (archived)`, and so does the document title once its last file is gone (`Invoice.pdf` becomes `Invoice (archived).pdf`). Archived documents and versions are not imported again until the mark is removed in Paperless NGX. With this option off, deleting a file deletes its version or document in Paperless NGX. In both cases the deletion is refused while Paperless NGX cannot be reached.
- **Deletions in Paperless NGX:** a document deleted in Paperless NGX (moving it to the trash counts) removes its files in ERPNext, a deleted version removes its file.
- **The whitelist decides:** only files of whitelisted DocTypes are synced, in either direction. Removing a DocType from the whitelist leaves its files untouched on both sides. Adding it again sends their metadata to Paperless NGX once more.

Limits worth knowing: Frappe's attachment list shows attachments of the same name only once (the newest), and its delete button there deletes all of them. For records synced with Paperless NGX the server deletes them one after another, the original last, and finishes even if you close the window. If Paperless NGX has to keep the original because other files still hold versions of it, you are asked first, with the places of those files, and nothing is deleted before you answer. While Paperless NGX cannot be reached, nothing is deleted. The same applies to *Actions > Delete* in the file list. A file that cannot be deleted is skipped and named with the reason, for example because its upload is still running; the others are deleted. The deletion only waits for changes from Paperless NGX that are being processed at that moment (webhook, tag reconciliation). More than 10 files are deleted in the background.

## Requirements

- Frappe v16 (ERPNext v16 optional), Python 3.14 or newer
- Paperless NGX 3.0 or newer with an API token of a **superuser**
- `PAPERLESS_CONSUMER_DELETE_DUPLICATES` must stay **off** in Paperless NGX (the default), because every file needs a document of its own
- Optional: app `svan_base`. The app then appears below the *SVAN* entry instead of on its own.

## Installation

Use the branch matching your Frappe major version: `version-16` for Frappe v16 (`staging-16` holds the next state before it reaches `version-16`).

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch version-16
bench --site $SITE install-app svan_paperless_bridge
```

The installation adds custom fields to File and User, fills the file type whitelist and creates the user *Paperless NGX* (disabled, cannot log in), in whose name party and custom field values taken over from Paperless NGX via the webhook are saved. Tags and file names from Paperless NGX and changes made by the five-minute runs appear as *Administrator*.

## Configuration

Open **Paperless NGX > Settings** (see [Where to find it](#where-to-find-it)):

1. **Basics:** API URL, API token and a default correspondent (created in Paperless NGX if it does not exist). Saving tests the connection and warns if the token does not belong to a superuser.
2. **DocType Whitelist:** the DocTypes whose attachments are synced. Per row:
   - *Paperless Document Type Name*, which defaults to the DocType's name.
   - Optionally the *Party Fieldname*, the field holding the party (e.g. `customer`). The party becomes the correspondent. A Dynamic Link works as well, e.g. `party_name` on Quotation. Without a party field the default correspondent applies.

   An empty whitelist syncs nothing.
3. **File Type Whitelist:** prefilled with the types Paperless NGX handles out of the box. An empty list syncs nothing.
4. **After The Transfer / Deleting Files / Preview Access Control:**
   - whether the content is kept only in Paperless NGX (default: on),
   - whether deleting archives instead (default: on),
   - whether the preview checks the document permissions of Paperless NGX (default: on). For that check each user stores a personal API token in their user form (section *SVAN Paperless NGX*).
5. **Custom fields (optional):** under **Mapping > Custom Fields** choose which ERPNext fields feed which Paperless NGX custom field. One custom field may be fed from several DocTypes. The ID (`name`) of the record can be a source too.
6. **Feedback from Paperless NGX (optional, recommended):** click *Generate Secret* in the section *Feedback From Paperless NGX (Webhook)*. Then create a workflow in Paperless NGX with trigger *Document Updated* and a webhook action, using the values listed in the help text of that section. Without it, ERPNext learns of changes in Paperless NGX only through the scheduled comparison (deleted documents and versions, new versions, titles and labels, deleted or renamed tags, custom fields and correspondents) and the daily import. Tags of a single document then come back with the next run; its correspondent and custom field values not at all.
7. **File import (optional):** in the section *File Import From Paperless NGX* choose a custom field mapping as *Reference For Import*, and optionally an *Import Tag* that a document must carry. Every whitelisted DocType needs a source in that mapping; while the reference is set, files of a DocType without one are not transferred. When you save, a dialog warns about such gaps and about files whose reference has to be sent to Paperless NGX first. *Attempts While No Business Document Is Found* (default 10) limits how often a document without a matching record is retried.

From then on, scheduled jobs do the work, see [When things are transferred](#when-things-are-transferred). The button groups *Sync* and *Maintenance* in the Settings start single steps by hand.

## Where to find it

The settings and lists sit in the sidebar **Paperless NGX**. You reach it as follows:

| Setup | Way there |
|---|---|
| With `svan_base`, app navigation (Frappe 16.50 or newer) | SVAN rail > **Paperless NGX** |
| With `svan_base`, desktop icons | **SVAN** > **Paperless NGX** |
| Without `svan_base`, app navigation | App screen > **SVAN Paperless NGX Bridge** |
| Without `svan_base`, desktop icons | **Paperless NGX**, or **SVAN** > **Paperless NGX** if another SVAN app has created that folder |

| Where | What |
|---|---|
| **Settings** | Connection, whitelists, options, webhook, import, buttons for manual runs |
| **File Type** | Known file types and their MIME types |
| **Mapping > Tags / Custom Fields / Correspondents** | Which ERPNext tag, field or party corresponds to which Paperless NGX entry, and the *Bidirectional* switch per row. Tag and correspondent mappings are created automatically, custom field mappings by hand. |
| **Sync Log** | Every transfer event and error; *Actions > Export as JSON* downloads the selected entries. Rejected webhook calls are counted in one entry per minute. Entries older than 90 days are removed by Frappe's log cleanup. |
| **File** form | Field *Sync Status*, sidebar section *Duplicates*. The preview works as before, even when the content comes from Paperless NGX. |
| **User** form | Section *SVAN Paperless NGX*: personal API token |

Sync status of a file: empty = not synced, `pending` = waiting, `syncing` = in progress, `synced` = done. `broken` marks a known unsolvable case, e.g. a file type Paperless NGX rejects. `deleted` marks a file whose Paperless NGX document is already gone while its deletion in ERPNext is still pending.

<details>
<summary><b>Buttons in the Settings</b></summary>

Only System Managers can use them, and only with the Settings saved. Except *Reset Import Queue* and *Reset Broken*, every button starts a background job and returns at once. Results appear in the **Sync Log**.

**Sync** (the scheduled steps, at once and without their time and batch limits):

| Button | What it does | When to use it |
|---|---|---|
| Transfer New Files | Uploads all files waiting for transfer | You do not want to wait for the next five-minute run |
| Finalize Pending Transfers | Asks Paperless NGX whether uploaded files are processed and completes them (status `synced`, content removed if so configured) | Files hang in `syncing` |
| Update Metadata Now | Sends pending metadata changes (tags, party, custom fields, file names) to Paperless NGX | Right after changing many records or the reference |
| Reconcile Global Metadata Changes | Applies tags and custom fields deleted or renamed and correspondents renamed in Paperless NGX | After clean-up work in Paperless NGX |
| Compare With Paperless NGX Now | Removes files whose document or version was deleted in Paperless NGX, attaches new versions and takes over renamed titles and labels | After deleting or restoring in Paperless NGX |
| Import From Paperless NGX Now | Looks for documents changed in Paperless NGX since the last run and imports or moves them | Without webhook, or when an import should not wait for the daily run |

**Maintenance:**

| Button | What it does | When to use it |
|---|---|---|
| Reset Import Queue | Gives imports that stopped (no or several matching records, error) new attempts | After creating the missing record or fixing the reference |
| Reset Broken | Sets all files with status `broken` back, so they are checked and transferred again | After the cause was fixed, e.g. a new file type in Paperless NGX |
| Classify Now | Checks against the whitelists which files are to be transferred, without transferring | To see the effect of a whitelist change at once |
| Finalize Stuck Deletions | Completes deletions in ERPNext whose Paperless NGX part has already succeeded | Files remain with status `deleted` |
| Delete Physical Files Retroactively | Removes the local content of already transferred files that still have it (asks first) | After switching on *Keep File Content Only In Paperless NGX* |

*Generate Secret* next to the field *Webhook Secret* creates a new secret. Enter it in the Paperless NGX workflow as well.

</details>

## When things are transferred

<details>
<summary><b>Immediately or with the next run</b></summary>

The scheduled jobs run every five minutes. The import runs once a day as a safety net.

**ERPNext to Paperless NGX**

| Event | When |
|---|---|
| File attached | One attempt right after saving, in the background. If it fails, with the next run. Paperless NGX processes the upload on its own; the next run marks the file `synced` and removes the content if so configured. |
| Tags, party or mapped fields of the record changed, record or file renamed | Noted at once, sent with the next run; a tag goes to every document of the record |
| ERPNext tag or party name renamed | Immediately (the Paperless NGX tag or correspondent is renamed) |
| File deleted | Immediately (archive mark or deletion in Paperless NGX); a few seconds later the record loses the tags only that document carried, unless it was the last one |
| Whitelist changed | With the next run; files of a DocType added again get their metadata sent |

**Paperless NGX to ERPNext**

| Event | When |
|---|---|
| Tag of a document added or removed | Immediately via webhook, otherwise with the next run; changes only the record, not its other documents |
| Correspondent, custom field values, title or version label of a document changed | Immediately via webhook; without webhook titles and labels with the next run, the rest not at all |
| Version added or deleted | Immediately via webhook, otherwise with the next run |
| Document deleted (also to the trash), document or version restored from the trash | With the next run (Paperless NGX reports neither) |
| Tag or custom field deleted or renamed, correspondent renamed | With the next run (Paperless NGX reports neither) |
| Document with document type and reference of a record (import), or its document type or reference changed | Immediately when Paperless NGX reports a change of the document via webhook, otherwise once a day |

</details>

## Updating

1. Take a backup including files. If the content is kept only in Paperless NGX, back up Paperless NGX as well.
2. Pull the new version of the app's branch, e.g. `git -C apps/svan_paperless_bridge pull`.
3. Run `bench --site $SITE migrate` (also updates the custom fields and the scheduled jobs) and `bench build --app svan_paperless_bridge`.
4. Restart the bench (`bench restart`).

`bench update` covers steps 2 to 4 for all apps of the bench at once.

Updating from a version without *Archive Instead Of Deleting* switches it on. From then on, deleting a file in ERPNext no longer deletes anything in Paperless NGX. Switch it off in the Settings to keep the previous behaviour.

## Uninstalling

First restore the content of the files kept only in Paperless NGX. Otherwise their only copy is in Paperless NGX and the files can no longer be opened in ERPNext:

```bash
bench --site $SITE execute svan_paperless_bridge.utils.maintenance.restore_physical_files_from_paperless
bench --site $SITE uninstall-app svan_paperless_bridge
```

Uninstalling removes the app's custom fields on File and User. The user *Paperless NGX* stays, as the history of records refers to it. The documents in Paperless NGX stay.

## Development

Source strings are English, the German translation lives in `svan_paperless_bridge/locale/de.po`. Code style is enforced by `pre-commit` (`pre-commit install`). Architecture and internals: [AGENTS.md](AGENTS.md).

## License

GPL-3.0
