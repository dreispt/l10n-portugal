# Provider invoice PDF — spec

**Status:** in progress
**Date:** 2026-11-21
**Scope:** `l10n_pt_account_fiscal_provider` —
`account.move` invoice PDF rendering and Send & Print paths.
**Related:** `readme/SPECS-document-series.md` (series selection
contract), `docs/L10N_PT_INVOICE_API.md` (provider survey)

## Context

Customer invoices issued through a legal document provider (InvoiceXpress and future
providers) already have an official PDF that the provider manages. Letting Odoo render
its own PDF for those moves would produce a non-official copy that could be printed or
sent to the customer. Portuguese customer invoices without any provider still need a
printable document, but it is not a fiscal document, so it must be labeled as a
proforma.

## Spec

### Issued document lookup and PDF ownership

- Invoice Print, Send and report rendering may reuse a registry PDF only
  for the invoice's issued remote document. Newer historical rows do not
  replace that document.
- PDF retrieval and source cancellation prefer the recorded issuer. The
  configured provider is a fallback only when there is no registry evidence.
- Registry cancellation invalidates linked and merged receipt PDFs.
  Payment cancellation handles legacy cached PDFs when there are no receipt
  rows.

### Provider-backed documents never get an Odoo PDF

- Applies to posted `out_invoice` and `out_refund` moves that have
  `l10n_pt_doc_provider_id` set or `l10n_pt_doc_id` set — that is, moves assigned to a
  legal provider or already linked to an issued document.
- Covers both entry points:
  - direct report Print (`ir.actions.report`, `account.account_invoices`);
  - Send & Print (`account.move.send._generate_and_send_invoices`), including the
    proforma fallback path.
- Only a PDF fetched from the provider and linked as the move's official document may be
  used. PDFs that Odoo generated earlier for the move are not trusted.
- For issued documents the stored PDF lives in one of two slots: the move's
  `invoice_pdf_report_file` attachment or the fiscal document registry row's
  `pdf_attachment_id` (both point at the same `ir.attachment` — adapters link,
  never duplicate). Provider and document type are frozen at issuance, so no
  other path can write a different PDF there.
- PDF retrieval happens at issuance (best-effort, inside `_post`) and on
  demand through the Print action, which fetches by
  `l10n_pt_doc_id` via the provider's `_get_fiscal_document_pdf` and store
  the result. Every other consumer — Send & Print, portal and direct
  download, and the report stream itself — reads the stored file and never
  calls the provider API.
- A provider move without `l10n_pt_doc_id` blocks before any fetch or issuance — there
  is no remote document to fetch.
- A missing stored PDF is a retryable error on download and Send &
  Print paths. Direct Print degrades gracefully instead: the QWeb report
  renders with `l10n_pt_pdf_uncertified` set and a visible
  "NON-CERTIFIED DOCUMENT" banner, so an uncertified copy can never be
  mistaken for the fiscal document. Issuance that already completed is
  not rolled back; Send & Print logs the error on the invoice chatter
  and skips it instead of failing the batch.
- Moves without a provider keep standard Odoo behavior.
- Draft moves of provider documents print the provider-rendered
  preview when the adapter implements the optional
  `_get_draft_document_pdf` hook: the print action downloads the
  returned bytes instead of the native draft report. The hook
  receives bytes-or-None semantics — None or an unexpected failure
  falls back to the native render, while a UserError (the preview is
  still generating) propagates so the user retries rather than
  printing the wrong document. The preview is stored in a single
  reused `draft-preview.pdf` attachment overwritten on each print.
  Draft previews create no fiscal document registry rows: the
  registry stays the audit trail of issued documents.

### Where the stored PDF lives (core mechanism)

Core has no real `invoice_pdf_report_file` column. It is a
`fields.Binary(attachment=True)`, so the ORM stores the bytes in an
`ir.attachment` row keyed by `(res_model='account.move', res_id=<move>,
res_field='invoice_pdf_report_file')`. `invoice_pdf_report_id` is a computed,
non-stored `Many2one('ir.attachment')` that re-finds that row through
`_compute_linked_attachment_id` — a direct Many2one would expose every
attachment on the move to the user, this way only the PDF-field attachment
resolves.

- Core writes the slot only in `account.move.send._link_invoice_documents`,
  during Send & Print. Plain Print never populates it.
- Core consumers of the slot: `_get_invoice_legal_documents[_all]` (portal
  and direct download), `is_move_sent`/`highlight_send_button`, and
  `_detach_attachments`, which deletes the attachment when the move resets to
  draft so the PDF regenerates. `ir.attachment.unlink` detaches
  (`res_field = False`, renamed) instead of deleting under
  `restrictive_audit_trail` companies.
- This module reuses the same triple in `_l10n_pt_ensure_document_pdf`, so
  the provider PDF becomes "the" invoice PDF for every core consumer with no
  extra wiring. The fiscal document registry row's `pdf_attachment_id` links
  the same attachment for sources that are not `account.move` (payments) and
  for audit.
- `_l10n_pt_report_pdf_attachment` is the single resolution point for report
  streams: `account.move` prefers `invoice_pdf_report_id`, other mixin models
  fall back to the latest done registry row's `pdf_attachment_id`. Records
  with no stored PDF fall through to the normal QWeb render marked
  `l10n_pt_pdf_uncertified`.
- Only Odoo's invoice, payment receipt, and delivery slip reports substitute
  fiscal PDF streams. Other reports on the same models keep their native rendering.

### Portuguese invoices without provider render as proforma

- A posted `out_invoice` on a Portuguese journal (fiscal country PT) with no provider
  assigned or configured and no `l10n_pt_doc_id` renders through the native Odoo report
  with the proforma title.
- Excluded from this rule: non-PT journals, drafts, credit notes (`out_refund`) and any
  provider-backed move. Those keep the standard titles. Provider-backed moves are never
  labeled proforma.

### Eager fetch at posting

- Posting may attempt the provider PDF fetch right after document issuance, but a
  missing or unavailable PDF must not roll back the successfully issued legal document.

### Posting a batch is all-or-nothing locally

- `_post` validates every due move before calling `super()._post()`: journal
  provider match, adapter presence, document type and the provider's
  `_check_document_before_issue` hook are all pre-flight checks, so
  configuration errors reject the batch before anything posts or any
  remote document is issued. The hook defaults to a no-op; providers
  override it (with the usual `self.code` guard) to reject documents
  their API cannot issue — it runs again inside
  `_create_fiscal_document`, so both paths enforce the same rules.
- Document issuance then runs per posted move inside the same transaction.
  A provider failure on any move rolls back the whole batch — moves return to
  draft — while remote documents already issued stay issued. `_create_fiscal_document`
  must therefore be idempotent so a repost links the existing remote document
  instead of duplicating it.
- After a successful issuance the move's `name` becomes the provider's legal
  document number (e.g. `FT FT2026A/1`). The rename is skipped for
  hash-chained moves (`inalterable_hash` set) and when another posted move in
  the same journal already uses the number; a `UserError` during the rename is
  logged and never rolls back the issued document. Issued documents are
  excluded from `_get_last_sequence_domain` so legal numbers cannot feed the
  journal sequence computation.

### Provider defaults are a creation-time snapshot

- New sale documents copy the journal's provider (including none) and document type
  when they are created. Values passed explicitly or through context defaults win.
  Posted and cancelled documents keep their stored values; journal edits never
  rewrite them.
- Changing a journal's provider refreshes the provider and type of unissued draft
  invoices and credit notes on that journal whose provider differs. Drafts that
  already match, posted documents and issued documents are untouched. Other journal
  edits do not refresh document defaults.

### Posting requires the journal's provider

- A draft customer invoice or credit note whose stored `l10n_pt_doc_provider_id`
  (including none) differs from its journal's configured provider cannot be
  posted. The check runs before posting and before any provider request, so a
  mismatched move never reaches document issuance.
- Confirming a document that will be issued on a series-capable provider
  requires `l10n_pt_doc_series_id` to be filled; the journal pin only
  prefills the draft default. The check runs in `_post` before any remote
  call, alongside the other pre-issuance validations.
- A payment that liquidates issued fiscal documents likewise requires a
  Receipt Series pick before its receipt is issued; the check runs in the
  partial-reconcile hook and rolls the payment posting back with it.
- Providers may opt out of automatic receipt creation per fiscal journal
  through `_auto_create_payment_receipts(journal)`. Payment posting and
  reconciliation then skip receipt creation and the Receipt Series
  requirement, while explicit `l10n_pt_create_document()` calls remain
  available.
- Soft posting may still queue future-dated moves; the check applies when a move
  is actually due, not when it is scheduled.

### Provider registry records

- Provider identity is a durable `l10n_pt.fiscal.provider` row with an
  immutable stable code and a stable database ID. Journals and documents
  reference the record; the code doubles as the adapter discriminator —
  each adapter declares it through `selection_add` on `code` and
  overrides the contract methods guarded by `self.code` (the
  `payment.provider`/`delivery.carrier` pattern).
- A journal may only select an installed implementation: the selector lists
  only active records, and records cannot be created or opened manually. The
  record's `active` flag is synced from the loaded adapters on every registry
  load and by the selection `ondelete` policy at uninstallation, so
  uninstalled adapters leave an archived record behind.
- Historical records survive adapter uninstallation. Issued documents keep
  printing their cached provider PDF without errors even when the adapter is
  gone; without a cached PDF, Print renders the marked uncertified copy.
- Posting a draft sale document that still references a removed adapter is
  blocked before issuance and before any external provider request.
- This is the first 20.0 release of the framework; there is no migration from
  the unreleased selection-based prototype.

### Legal document download resolves the provider PDF

- `_get_invoice_legal_documents_all` (portal download) and
  `_get_invoice_legal_documents("pdf")` (direct download) return the stored
  provider PDF for provider-backed moves, then delegate to `super()` so extra
  formats are preserved. They never fetch: a missing stored PDF raises the
  retryable "has not been retrieved" error pointing to Print — there
  is no provider fallback to a local render.

### Cancelling voids the provider document

- `button_cancel` on an issued document calls the provider's
  `_cancel_fiscal_document` before the local cancel; the remote document must be voided
  first because a cancelled move can never be reconfirmed. A provider refusal
  or a missing adapter blocks the whole cancel — nothing changes locally.
- The contract default refuses cancellation, so providers that cannot void
  documents block local cancels rather than orphaning the remote document.
- Batch cancels resolve every provider before any remote call, and reject
  already-cancelled moves up front, so a late failure cannot leave earlier
  documents voided while the batch is rejected. `_cancel_fiscal_document` must be
  idempotent so a retry after a mid-batch provider failure converges.
- Cancelled documents keep their `l10n_pt_doc_*` identity and cannot return to
  draft; corrections go through credit notes.
- The move form shows a Cancel button on posted moves with `l10n_pt_doc_id`
  (draft moves keep the core one); it opens the `l10n_pt.move.cancel`
  wizard, which collects the annulment reason and forwards it through the
  `l10n_pt_doc_cancel_reason` context key to `button_cancel` and the
  provider's `_cancel_fiscal_document`. Providers that need a reason read
  it from the context; callers outside the wizard get no key.
- Once the provider confirms the annulment, the document records the audit
  trail — `l10n_pt_doc_cancel_reason` (the wizard reason when supplied),
  `l10n_pt_doc_cancelled_by` and `l10n_pt_doc_cancelled_date` — shown on the
  invoice form's Portugal Fiscal Document tab. The same fields exist on
  `account.payment` for receipt voids.
- After a confirmed annulment the stored provider PDF is re-downloaded
  (`_l10n_pt_refresh_fiscal_document_pdf`, best-effort) so the certified
  copy shows the cancelled state instead of the pre-annulment render.
  Providers that regenerate the annulled PDF asynchronously — the
  immediate fetch can only fail — opt out through the
  `_fetch_pdf_on_cancel` hook and leave retrieval to the Print action.
- The PDF issued before annulment is an audit artifact only. It is
  detached and renamed rather than deleted. No current print, download or
  preview path may present it as the document's current PDF, although it
  remains manually retrievable from the attachments.
- A multi-receipt payment's merged `<payment>-receipts.pdf` is a derived
  print artifact. Annulment of any constituent receipt invalidates it in
  the same way, both for payment cancellation and per-row annulment. The
  next print rebuilds a separate merged attachment from fresh copies of
  the rows selected by the receipt print policy: valid rows, or the
  annulled rows when the payment is fully voided. The missing-registry
  fallback applies the same unpinning to cached receipt artifacts.

### Provider boundary

- The InvoiceXpress adapter (#200 work) supplies `_get_fiscal_document_pdf` and remains
  unchanged. This spec defines framework behavior only.

## Decisions

- 2026-11-21: Provider and document type are snapshotted at creation instead of being
  recomputed from the journal while drafting (supersedes the earlier draft-recompute
  design). Journal provider changes explicitly refresh only unissued drafts, so
  posted and issued documents always keep the values they were created with.
- 2026-11-22: Provider identity moves from a transient selection string to durable
  `l10n_pt.fiscal.provider` rows so history survives adapter uninstallation.
- 2026-12-23: Annulment keeps the pre-annulment PDF only as a detached audit
  artifact, never as the current print/download/preview copy. A merged
  multi-receipt printout is a derived artifact invalidated with any
  constituent receipt.

## Non-goals

- Changes to provider adapters or to the document issuance flow.

## Tasks

- [x] Write this spec
- [x] Add regression tests (`tests/test_provider_invoice_pdf.py`)
- [x] Implement provider PDF policy and PT proforma rule
- [x] Green round on `l10n-pt-provider-pdf-verify`

# Issuance and PDF-fetch eagerness — spec

**Status:** accepted
**Date:** 2026-12-17
**Scope:** `l10n_pt_account_fiscal_provider` (configuration, invoice/receipt
enforcement), `l10n_pt_stock_fiscal_provider` (guides),
`l10n_pt_sale_fiscal_provider` (quotations)
**Related:** `l10n_pt_sale_fiscal_provider/readme/SPECS.md` (SF-14),
`l10n_pt_stock_fiscal_provider/readme/SPECS.md` (ST-PDF)

## Context

- Today each document family hard-codes how eagerly fiscal documents are
  generated. Invoices and receipts self-issue at posting; guides self-issue
  at validation; quotations only issue through an explicit action.
- PDF fetching is similarly hard-coded: eager bounded polling after
  issuance, on-demand at print time, or manual retry.
- Operators want this as provider configuration. Two independent concerns
  drive it — **issuing** the document and **fetching the PDF** — but they
  surface as one selection per document family whose values encode both
  axes as a package.
- A provider record represents one integration account instance and
  carries everything account-level: credentials and these policies. The
  cardinality follows the account semantics of each adapter —
  InvoiceXpress accounts are per company, so each company links to its
  own provider record; FaturaCerto accounts are cross-company, so one
  record serves every company. The configuration is therefore never per
  journal or per operation type, and its effective scope — per company or
  global — is the adapter's account scope.

## Spec

### One policy selection per document family

The provider record carries one selection field per document family:
`invoice_policy` and `receipt_policy` in the account framework,
`guide_policy` added by the stock module and `quotation_policy` by the
sale module — each module owns the policy of the document family it
implements, on the shared provider model. Each value encodes the
issuance timing and the PDF fetch behavior together:

- `automatic` — issue at the business event, blocking it on failure.
  After issuance, poll the provider PDF with the bounded retry (4
  attempts, 2s apart) so the certified copy is attached to the document
  and the chatter note.
- `on_print` — no issuance at the business event. Printing or sending
  triggers issuance best-effort and fetches the PDF in the same go. A
  failed issuance or fetch never blocks the printout, which falls back
  to the uncertified rendering.
- `manual` — issuance only through the explicit action. Printing or
  sending without a current valid document is blocked with an error
  naming the action. The PDF is fetched on demand: print-time single
  attempt or the explicit *Retry Fiscal PDF* action.

Explicit issuance always attempts the bounded PDF poll regardless of
mode: it is a deliberate action and the user is already waiting.

### Settings surface: company links to its provider record

Users configure the policies in **Invoicing/Accounting Settings**, not in
the debug-level provider menu. The adapter owns the surface:

- `res.company` gains an adapter-specific link field (e.g.
  `invoicexpress_provider_id`) pointing at the provider account record
  serving that company. The link is a plain many2one with the standard
  *Create and edit* option — no custom initialization action. Creating
  the provider record from settings and filling its credentials in the
  provider form is the onboarding flow for a new company.
- The settings record exposes the link field and, once linked, the four
  policy dropdowns as plain `related` fields with `readonly=False` —
  the provider record stays the single source of truth, and the ORM's
  related-field write-through replaces any compute/inverse or
  get/set-values glue. Policy dropdowns are hidden while no provider is
  linked, because a write with an unset link would silently go nowhere.
- The link field has no `default=`: auto-linking every company to the
  first provider row would silently share one company's account with
  another in the per-company-account adapters. Setup is manual instead:
  new companies link or create their provider account in settings, and
  databases upgrading with credentials are linked by the migration
  scripts. There is no automated initialization — a provider row only
  exists because a user or a migration created it.
- Selection lists are not duplicated: the provider model exposes
  per-family selection methods (e.g. `_selection_invoice_policy`) that
  both the provider fields and the settings related fields use.

### Per-family applicability

**Fiscal Documents in Portugal** keeps the provider connection and the
company-wide series link and sync above the document-specific sections.
Credentials and single-provider sync remain on the provider record.

- **Certified Invoicing**: sales journal configuration, certified
  invoice PDF retrieval, and receipt issuance.
- **Certified Transport Docs**: the default for invoices used as
  transport documents, and guide issuance policy when available.
- **Certified Sales Docs**: the provider for quotations and pro formas,
  and its quotation issuance policy when available. This subsection
  belongs to the sales bridge and does not control invoices.

- **Invoices, credit notes, debit notes** (`invoice_policy`): issuance is
  fixed automatic at posting and blocking — the invoice legally cannot
  exist without its fiscal document. The selection only chooses the PDF
  axis: `automatic` (default) polls after issuance; `manual` never polls,
  keeping posting fast and fetching on print demand or retry.
- **Receipts** (`receipt_policy`): all three modes, default `automatic`.
  In `manual` and `on_print` modes payments/reconciliation do not create
  receipts. The payment form always offers explicit actions: an *Issue
  Receipt* button to issue on demand and a print action for the receipt,
  so manual operation does not depend on the reconciliation automation.
  The existing provider opt-out (`_auto_create_payment_receipts`) and
  the InvoiceXpress company toggle remain orthogonal master switches.
- **Guides** (`guide_policy`): all three modes, default `automatic` at
  validation. `manual` and `on_print` apply the same print rules as
  quotations to the delivery slip.
- **Quotations** (`quotation_policy`): `manual` (default, current SF-14
  behavior) or `on_print` — no `automatic` value, since quotations have
  no issuing business event; print/send is their emission moment.

### Interactions

- Switching policies never affects already-issued documents.
- The blocking error in `manual` mode names the exact issuing action,
  as quotations already do.
- Print/send of documents whose family is in `manual` mode is blocked
  even in batch operations — a hard stop is preferable to silently mixed
  uncertified output.

## Alternatives considered

- **Separate selections for the issuance axis and the PDF axis.**
  Rejected: most combinations are meaningless (e.g. manual issuance with
  eager PDF has no event to be eager at), so a single selection encoding
  both axes is simpler and impossible to miscombine.
- **An `automatic` value for quotations issuing at order confirmation.**
  Rejected: confirmation is not a fiscal emission event and would
  consume numbering for orders never sent to the customer.
- **Per-journal configuration.** Rejected: the policy belongs to the
  provider account, not to the journal using it. Per-company granularity
  is not a separate decision — it emerges from the adapter's account
  cardinality: per-company accounts (InvoiceXpress) yield per-company
  policies, cross-company accounts (FaturaCerto) yield global ones.
  Per-journal granularity can still layer on later without invalidating
  the provider-level default.
- **Fixed-automatic receipts like invoices.** Rejected: receipt volume
  is high and not all deployments legalize receipts; explicit issuance
  and print-time issuance are legitimate operating modes.

## Tasks

- [x] Provider: four policy fields, defaults, form view exposure
- [x] Account: invoice PDF fetch honors `invoice_policy`
- [x] Account: receipt creation honors `receipt_policy`; payment form
  gains *Issue Receipt* and print actions
- [x] Stock: validation issuance honors `guide_policy`; delivery-slip
  print implements `on_print`/`manual` rules
- [x] Sale: `on_print` mode reintroduces print/send-time issuance
  (best-effort) alongside the current `manual` blocking behavior
- [x] Tests per family and mode; SPECS cross-references in the sale and
  stock modules
- [x] Settings surface: company→provider link, related policy dropdowns,
  migration-time linking of existing companies (in `l10n_pt_account_invoicexpress`)

# Credentials on provider records — spec

**Status:** in progress
**Date:** 2026-12-21
**Scope:** `l10n_pt_account_invoicexpress` and the InvoiceXpress
stock/sale adapters

## Context

Phase 1 put the policy dropdowns in settings, editing the provider
record through the company's `invoicexpress_provider_id` link. But the
credentials and behavior toggles still live on `res.company` — a
borrowed convenience from when the settings UI needed company storage.
A provider record is one integration account instance, so everything
account-level belongs on it: credentials, behavior options, policies.
The company record only links to the account serving it.

## Spec

- The four InvoiceXpress configuration fields move from `res.company`
  to `l10n_pt.fiscal.provider` (adapter-inherited, keeping the
  `invoicexpress_` prefix since several adapters share the model):
  account name, API key, and the sync-contact-details toggle. The legacy
  automatic-receipts boolean does not move: it is subsumed by the
  receipt policy — the migration maps it, `True` to `automatic` (the
  default) and `False` to `manual`.
- Runtime resolution is uniform: the adapter's `_get_provider` override
  is the single public resolution method, returning the provider row
  linked to the company — the one passed, or the environment company
  for document-less calls. Every credential or option check resolves
  through it — `_get_config`, the `_is_available` checks across the
  account, stock and sale adapters, `_auto_create_payment_receipts`,
  the journal configuration constraint, and the framework's registry
  flows — so validation and issuance can never disagree on the account
  serving the operation. There is deliberately no fallback for
  unlinked companies: resolution returns nothing and callers fail or
  report unavailability, rather than guess which account might serve
  them. Row identity carries no account semantics either: PDF retrieval
  and cancel flows compare the issuer's adapter code, never the row —
  documents are not re-pointed by the migration, so pre-migration
  rows diverge from the company's linked row by design. Partner
  synchronization passes the document's company explicitly, falling
  back to the environment company only for document-less calls.
- Settings keep the current UX: the credential and toggle inputs become
  related fields through the company link, so editing them in settings
  writes the provider record. The link field carries
  `default_code` context so records created through it are valid
  InvoiceXpress providers — `code` is required and readonly, so
  quick-create without it would fail or produce dead rows.
- The stock adapter's automatic picking-type configuration moves its
  trigger from company writes to provider writes: when an InvoiceXpress
  provider row gains credentials, the outgoing operation types of the
  companies linked to it are configured, resolving the row per company
  through the link rather than the `_get_provider` singleton.
- Policies keep their spec defaults — `automatic` for invoices,
  receipts and guides, `manual` for quotations — which are the
  pre-feature behaviors, so no creation or migration path can produce
  a behavior change. ORM defaults cover every create path, including
  rows created by the migration.
- The framework's `UNIQUE(code)` constraint is dropped: it enforced the
  singleton era. `_get_provider` keeps its `limit=1` lookup as a compat
  fallback, but operational resolution flows through journal/operation
  type rows and the company link instead.
- The InvoiceXpress `20.0.1.0.0` migration preserves 19.0 configurations:
  each company holding legacy credentials gets its own provider row —
  claiming an existing unclaimed InvoiceXpress row when there is one,
  otherwise a new row, which takes the ORM policy defaults. The legacy
  column values (read by SQL before the orphaned columns are eventually
  dropped) are copied onto the row, the company is linked, and the
  company's journals and operation types are re-pointed at its row.
  Documents are not touched: remote calls resolve credentials through
  the company link, never the document's row, and dispatch only depends
  on the row's adapter code.

## Alternatives considered

- **Keeping mirrored company fields as relateds.** Rejected: writable
  relateds on company would still write through to the provider row,
  adding indirection with zero benefit once settings resolve through
  the link.
- **Reusing one shared row for all companies.** Rejected: that is the
  FaturaCerto cross-company cardinality; InvoiceXpress accounts are
  per company, so rows must be per company for credentials to land on
  the right account.

## Tasks

- [x] Adapter: credential and toggle fields on the provider model and
  form view
- [x] Runtime resolution rework (account, stock, sale)
- [x] Settings: credentials related through the link, `default_code`
  context
- [x] Stock auto-configuration trigger on provider writes
- [x] Initial 20.0 migration with per-company rows and re-pointing
- [x] Tests updated; suites green

### AF-TRANSPORT: Invoice as a transport document

**Status:** accepted
**Date:** 2026-12-23

- [x] `l10n_pt_doc_is_valid_transport` on customer invoices marks the
  invoice as doubling as a transport document — a provider-agnostic
  concern, since the legally required mentions ride inside the
  observations every provider already transmits. The company-level
  setting *Invoices as Transport Documents* makes it the default for
  new invoices; the per-invoice switch on the fiscal page decides each
  case. Non-customer-invoices never carry the switch.
- Resolve the company setting when Odoo requests defaults for new
  records, not when it adds the invoice column. Existing invoices
  must not acquire transport status during a schema upgrade.
- [x] `l10n_pt_doc_loading_partner_id` (res.partner) on the invoice is
  the transport's loading address, editable on the fiscal page; empty
  means the company address. Invoicing a sale order seeds it with the
  shipping warehouse's address — the injection lives in
  `l10n_pt_sale_fiscal_provider`'s `_prepare_invoice` extension, and
  reads the warehouse opportunistically since the sale_stock glue is
  optional there.
- [x] Enabling the switch prepends the transport mentions — Local de
  Carga, Local de Descarga, Data e Hora de Transporte — to the top of
  the observations, above any text already written, prefilled with the
  loading address and the delivery address (falling back to the
  customer's). The transport date and time defaults to the current
  time in the user's timezone — review it before posting when the
  goods leave later. The
  injection is a one-shot template — it never duplicates, and editing
  or deleting the mentions is respected.
- [x] The mention wording is fixed Portuguese: it is document content
  for the tax authority, not a translated UI term.

### Registry boundary cleanup

- The registry owns the Fiscal Providers action. The account addon extends
  its views with issuance policies and series synchronization. The old
  account action remains addressable for existing links, but no menu uses it.
- The account addon keeps the invoice and payment smart buttons. Standalone
  registry navigation does not require an accounting source mixin.
- Remove unused credit/debit-note checks and reason parsing from the shared
  source mixin. If an adapter needs a shared corrective-document helper,
  put it on `account.move`, not in the registry or on stock sources.
