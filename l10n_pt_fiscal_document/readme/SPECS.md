# Fiscal documents — spec

**Status:** draft
**Date:** 2026-12-06 (revised 2026-12-07: module split, source link
and lifecycle)
**Scope:** `l10n_pt_fiscal_document` (registry, implemented),
`l10n_pt_account_fiscal_provider` (provider contract + account
bridge, implemented), `l10n_pt_account_faturacerto` (first adapter,
implemented).
**Related:** `docs/L10N_PT_INVOICE_API.md`, FaturaCerto OpenAPI
(`/tmp/fc-openapi.yaml` cache)

## Source identity (2026-12-27)

- `source_model` and `source_id` are the stored source link. Issuance and
  replay set them directly. Searches use the pair, and callers open the
  source on demand through `_get_source_record()` or the Open Related Document button.
- The accounting, Sales, and Stock access fields derive from the stored model
  and ID without resolving references to other models. Upgrades backfill the
  pair before computing those fields.
- A missing source is still a linked document, not unlinked accounting
  history. Registration takes the source from its explicit `source` argument.

## Context

Providers report fiscal documents that do not map 1:1 onto Odoo
documents. The known families:

- **Invoice documents (FT/NC/ND)** — issued 1:1 at invoice confirm.
  Already covered by `l10n_pt_doc_*` fields; they also get registry
  rows (decided 2026-12-06).
- **Recibos (RG)** — prove a payment event; issued and voided through
  the provider's `/recibos` endpoints.
- **Guias de transporte (GT/GR/GA/GC)** — cover a stock picking
  delivery; one picking can produce several.
- **Documentos comerciais (OR, PF, NE)** — cover a sales order; one
  sales order can produce several. OR = orçamento, PF = pró-forma,
  NE = nota de entrega.

Payment matching in Odoo is messy: users reconcile payments and credit
notes to invoices manually, and `account.partial.reconcile` rows are
volatile. Fiscal issuance must therefore never be an immediate side
effect of reconciliation — it hangs on user-confirmed lifecycle
points.

FaturaCerto API surface (OpenAPI 3.1): invoice docs via
`POST /documentos`; OR/PF via `POST /comerciais` (enum `[OR, PF]` —
NE is missing, see Open questions); guias via `POST /guias`
(`GT/GR/GA`, GC retired); receipts via `POST /recibos` (idempotent on
`referencia_externa`: new = 201, replay = 200),
`POST /recibos/{id}/anular`, `GET /recibos/{id}/pdf`. Document
`estado_pagamento`: `em_aberto`, `parcial`, `pago`, `nao_aplicavel`.

## Module layout (revised 2026-12-07: chained bridges)

- **`l10n_pt_fiscal_document`** — abstract registry: the
  `l10n_pt.fiscal.document` model, its views and the
  Invoicing menu, plus the `l10n_pt.fiscal.series` and
  `l10n_pt.fiscal.series.family` models. The series family model owns the
  shared AT document types and classes. The base `l10n_pt.fiscal.provider`
  model records provider identities without requiring an adapter. Series
  and families can exist without a provider or remote code. The addon
  depends on `account` for the menu parent and `related_ref` selection,
  not for provider workflow. Documents retain their historical provider
  code independently of the provider record.
- **`l10n_pt_account_fiscal_provider`** — the account bridge: the
  `l10n_pt.fiscal.provider` workflow contract (adapter code as a
  `selection_add` discriminator, like `payment.provider`),
  `fiscal.provider.mixin`, the provider-specific series extension and sync,
  the `account.journal` provider pointer, the `account.move` /
  `account.payment` orchestrators and the registry glue (smart
  buttons, draft/unlink guards, `related_ref` selection).
- **`l10n_pt_stock_fiscal_provider` / `l10n_pt_sale_fiscal_provider`**
  — future bridges, chained on the account bridge: they extend the
  mixin onto `stock.picking` / `sale.order`, add their own provider
  pointer and triggers, and extend `_select_related_ref_models`.
- **`l10n_pt_account_faturacerto`** — the FaturaCerto adapter:
  payload building, remote calls, registry writes. Extends
  `l10n_pt.fiscal.provider` and implements its contract.

Dependencies: `l10n_pt_fiscal_document` depends on `account`;
`l10n_pt_account_fiscal_provider` depends on `account` and
`l10n_pt_fiscal_document`; `l10n_pt_account_faturacerto` depends
on `l10n_pt_account_fiscal_provider`, `l10n_pt` and
`l10n_pt_fiscal_document`.

## Spec

### Trigger model — user-confirmed points only

Fiscal documents are issued at explicit lifecycle points, never as
silent automation:

| Odoo document | Fiscal docs | Trigger |
|---|---|---|
| `account.move` (customer invoice) | FT/NC/ND, 1:1 | post/confirm (existing flow) + registry row |
| `stock.picking` (delivery) | guias GT/GR/GA, N per picking | confirm OR (re)print |
| `sale.order` | OR, PF, NE | confirm OR on/before print |
| invoice `payment_state = paid` | RG, 1 per invoice | print request OR batch sweep (mass action, cron, period close) |
| invoice leaves `paid` | RG anulación | **immediate** on unreconcile/state change |

Issuance is deliberately lazy; voiding is deliberately eager — a
stale receipt claiming payment is worse than a missing one.

### Registry model (`l10n_pt.fiscal.document`)

**Registry read access:** Within allowed companies, a linked fiscal row
follows read access to its source. Each source bridge grants read access
only to rows whose source it can check. Accounting Read-only and Invoicing
users can also browse rows with no source reference. A missing or unsupported
source does not qualify as unlinked. Read access does not grant write access.
The registry is available under Invoicing Reporting without debug mode.
Its list and form do not offer manual creation.

**Series-family edits:** A family's company and provider must continue to
match every member series, including archived series. The model rejects
edits that would break this relationship.

**Design change (2026-12):** Store the issuer snapshot on each fiscal row.
This supersedes the separate issuing-account model and first-use reservation.
Both issuance and backfill supply `provider` and `provider_account` explicitly.
Identity is `(company_id, provider, provider_account, doc_type, doc_remote_id)`.
`-` identifies a historical row whose account has not been verified; verification
can replace it only after matching the remote document. Upgrades retain the
account linked to each existing row, without reading current credentials.

The issuer snapshot is not a credentials record. It remains available even
when its provider adapter is uninstalled.

The source-side provider mixin prepares common issuance values for
invoices, payments, and pickings. Sales prepares its own values.
Issuing flows supply the source company, normalized remote ID, and
document kind in those values.
The registry checks for replays and links the row to the source. It passes
prepared values through to the ORM, which enforces required fields.

Issuance records the account from the same configuration used for the remote
request. Changing settings or rotating credentials never changes existing
rows. Two accounts can issue documents with the same remote ID.

The upgrade copies linked issuers to the registry columns and retains the
existing strings on older rows. Missing account evidence uses `-`; a missing
historical provider stops the upgrade rather than guessing.

Series selection and validation stay in the issuance workflow. The registry
stores the reported document identity and does not link to or derive it from
a series. The optional registry `series_id` was considered for per-document
history and dropped because no downstream workflow uses it.

- Identifies every fiscal document a provider reports: identity
  (provider code, company, AT `doc_type`), remote id,
  `numero_completo`→`name`, ATCUD, state, date, total,
  currency, environment, `external_reference`, PDF link, Odoo link.
- `doc_type` is the AT document type code (`FT`, `NC`, `ND`, `RG`,
  `GT`, `GR`, `GA`, `OR`, `PF`, `NE`) as a Selection provided by an
  overridable method so providers can extend it. `state` is the local
  lifecycle (`done`/`cancel`) — registration creates `done` rows
  directly since the remote document already exists; the provider's
  own `estado` is not mirrored.
- `document_kind` is a **required** normalized `Selection` set by the
  adapter at registration (`invoice`, `receipt`, `transport`,
  `commercial`, `other`) — it lets consumers filter without knowing
  the provider's `doc_type` vocabulary.
- Uniqueness: `(company_id, provider, provider_account, doc_type, doc_remote_id)`.
  Registration is idempotent on those keys.
- `related_ref` (`fields.Reference` → `account.move`,
  `account.payment`) links the registry row back to the Odoo document
  it was issued from. The registry derives the link from the `source`
  argument and ignores `related_ref` in `vals` in both registration modes.
- The source-side provider mixin looks up its fiscal rows in batches.
  Its existing computed field exposes that history without storing another link.
- `pdf_attachment_id` links the PDF `ir.attachment`.
  `_create_pdf_attachment` is the registry-owned primitive that
  validates PDF bytes, creates one private attachment and links it
  to the registry row. The row owns the attachment by default. Invoice,
  payment and picking workflows explicitly attach it to their source
  record for native PDF fields or chatter.
  Providers return bytes; they never create attachments themselves.
  Attachment creation uses the caller's access rights.
- Annulment invalidates the PDF rendered before it. `_record_cancellation`
  detaches that copy from the source document's PDF slot, unlinks it
  from the registry row and removes it as the source's main attachment;
  the file is kept under a "(detached by ...)" audit-trail name. No
  print, download or preview path may serve it as the document's current
  PDF; whether the provider's annulled render is retrieved locally is a
  source-family-specific behavior. The accounting bridge passes the current
  invoice PDF and cached merged receipt PDFs to the same invalidation
  routine. It also clears the
  invoice PDF field cache so a subsequent print cannot reuse it.
- Rows are read-only for users (writes go through `sudo()` in
  `create_fiscal_doc`); the registry is an audit trail, not an
  editable list.
- Invoice docs (FT/NC/ND) get registry rows at issuance: the provider
  issue path registers the row; `related_ref` comes from the explicit
  source and stays empty without one.

### Source link and lifecycle (decided 2026-12-07; void-on-transition
revised 2026-12-08; orchestrators re-homed 2026-12-09)

- **Explicit source and preview**: this supersedes the older source
  inference rule below. New issuance requires an explicit source.
  Historical reports without a known source stay unlinked; remote IDs
  do not identify an Odoo source by themselves. The registry previews
  only its own attachment or provider link, never another document's
  current PDF. Existing registry links are not rewritten.
- **Issuance result**: prepare registry values from the adapter result before
  attempting storage. Pass only fiscal document values, not raw provider
  responses or lifecycle, attachment and audit fields. The issuing flow sets
  the document kind and supplies exactly one source. Before calling the
  registry, the issuing flow checks the legal number, known AT types, and
  company consistency. The ORM requires the remote ID and document type
  when inserting a row, including during historical imports.
- **Registry API**: `create_fiscal_doc(vals, source=...)`
  defaults to fresh issuance. Use `backfill=True` for migration rows,
  with the document kind in `vals`. Backfill may omit the source and
  legal number. Validation and storage errors propagate in both modes.
  The replay lookup and the new row use the same company: the supplied
  company or the active company. Issuing flows supply their source company.
- **PDF retrieval**: expected provider download failures do not block
  issuance. Registry and attachment write failures are not download errors.
- **Trigger**: the fiscal-document lifecycle hangs on the *source*
  document's state transitions, not on the registry row. The
  orchestrators live in `l10n_pt_account_fiscal_provider`:
  `account.move._post` calls `l10n_pt_create_document()` on each
  eligible posted move; `account.move.button_cancel` resolves every
  provider upfront and calls `_cancel_fiscal_document` per issued document;
  `account.move.button_draft`/`write` and `unlink` enforce the
  audit-trail guards.
- **Contract**: providers implement `l10n_pt.fiscal.provider`
  methods on their own model (`_create_fiscal_document`, `_cancel_fiscal_document`,
  `_get_fiscal_document_pdf`, ...), resolved per source
  via `l10n_pt_doc_provider_id.code` — the same dispatch shape as
  `delivery.carrier`. Provider code never extends `account.move`.
- **Ordering rule**: both directions are remote-first inside the
  source's transaction — issuance calls the provider during `_post`
  (`doc_remote_id` only exists after the API response) and void calls
  `_cancel_fiscal_document` before the local cancel in `button_cancel`. A
  provider failure aborts the transition and rolls back everything;
  `create_fiscal_doc`/`_cancel_fiscal_document` idempotency makes retries
  safe.
- **no deletion**: `unlink()` on `account.move`/`account.payment`
  raises `UserError` when any registry row is linked — sources are
  part of the audit trail and cannot be deleted, not even after
  their documents were voided (rows keep a valid `related_ref`).
- **Draft-reset guard**: moves with linked `done` registry rows
  cannot return to draft — corrections go through credit notes.
  Payments may return to draft: the transition voids the issued
  document first (same remote-first ordering as cancel) and
  reconfirming issues a new one. `account.move.button_cancel`
  additionally refuses to cancel the journal entry of a payment
  that has `done` registry rows, so payments are cancelled
  explicitly and their documents voided through their own flow.
- **`related_ref` is owned by the registry.** Values supplied directly in
  `vals` do not affect the link.
  `create_fiscal_doc(vals, source=None)`
  accepts the source record explicitly — the common case, since
  registration is triggered from the source document's own confirm
  flow. The original implementation used `_resolve_related_ref(vals)`
  when `source` was not given. It searched each model in
  `_select_related_ref_models` for
  the document carrying the same provider identity —
  `l10n_pt_doc_id == doc_remote_id`, plus provider code when
  `l10n_pt_doc_provider_id` exists. The lookup is duck-typed
  (`"l10n_pt_doc_id" in model._fields`) so the registry keeps its
  independence from the bridge modules. `_select_related_ref_models`
  lists `account.move` and `account.payment` (this module's `account`
  dependency); each bridge extends it with the source models it
  orchestrates. A unique match links; no match or several
  candidates left `related_ref` empty. This inference is superseded
  by the explicit-source rule above.
- **Cancel keeps the link.** `_record_cancellation` leaves `related_ref`
  intact — the audit trail preserves what the document was issued
  from. Smart buttons on `account.move`/`account.payment` count and
  list `done` and `cancel` rows, so a voided document stays visible
  on the cancelled source; guards and PDF selection keep using only
  `done` rows.
- **Draft state — evaluated, not adopted.** A `draft` state
  ("registered intent, issuance pending") was considered so a source
  confirm could record intent before the provider call — the
  InvoiceXpress precedent keeps fiscal documents in draft on
  validation errors. Rejected: keeping a failed row requires the
  orchestrator to catch the provider error instead of raising, which
  inverts the strict contract and lets a source post with an
  unconfirmed AT document; the rollback handling (errored rows,
  uniqueness re-keyed on `external_reference`, orphan semantics, a
  retry sweep, per-`document_kind` failure policy) costs more than
  the failure visibility it buys — the `UserError` already surfaces
  the failure and the unposted source is itself the record.
  Registration stays call-then-record: the row only exists after
  the provider confirms issuance, `doc_remote_id` is required. Revisit
  if issuance becomes asynchronous or deferred (e.g. batch sweeps):
  then `draft` carries `external_reference` as identity, `done`
  means provider-confirmed, `cancel` means abandoned pre-issuance.
- **Registry lookup**: source-linked searches use the caller's read
  access and company rules. Source cancellation elevates only the
  matching rows selected after checking write access on the source.
  The fiscal provider mixin exposes a non-stored `l10n_pt_fiscal_document_ids`
  for display. It contains only rows issued directly from the source,
  including cancelled rows. An invoice's smart button still includes
  receipts through its reconciled payments. Lifecycle checks and PDF
  selection use the source mixin's fresh registry search, not the
  cached display field.

### Cancellation ownership

- The registry's private `_record_cancellation()` records a confirmed cancellation
  and invalidates its current attachment and preview URL. The old attachment
  remains available for audit, not as the current PDF.
- The account provider addon exposes the remote cancellation button and
  dispatches to the adapter. If the provider refuses cancellation, the registry
  stays issued. Installing only the registry does not expose a remote action.
- The registry provides standalone configuration views for provider identities,
  series and families. The account addon extends those views with sync and
  accounting policies, without changing the base access rights.

### Guias and sales-order documents (future consumers)

- One `stock.picking` delivery can produce several guias; issuance
  on confirm or (re)print. Guide lifecycle (AT communication,
  contingency, regularization) is provider state on the registry row.
- One `sale.order` can produce several comercial documents (OR, PF,
  NE); issuance on confirm or on/before print.
- **NE gap**: FaturaCerto `/comerciais` accepts only `OR`/`PF` — NE
  (nota de entrega) has no provider type yet. Open question: request
  NE support, map NE to another type, or keep NE internal.
- Both are out of scope for the first iteration; the schema must not
  preclude them (generic `doc_type`, typed link fields added by the
  consumer module).

## Alternatives considered

- **Fields on `account.move`/`account.payment`** — rejected: wrong
  grain for M:N settlement and transport documents.
- **Typed models per document kind** — rejected for now: duplicates
  identity fields; satellite models remain possible later.
- **Polymorphic link table** (`res_model`/`res_id`/`role`/`amount`) —
  superseded 2026-12-06 by typed fields once cardinality became fixed
  (one receipt per invoice); itself superseded by `related_ref`
  (`fields.Reference`) once guias/sales-order documents made a second
  typed link inevitable.
- **Registry inside `l10n_pt_account_fiscal_provider`** — rejected
  2026-12-06: `l10n_pt_fiscal_document` is independent and survives
  that module's uninstall.

## Non-goals

- e-Fatura / AT direct integration; the registry stores what providers
  report.
- Multi-invoice receipts and `compensacoes[]` — never used.
- Talão de circulação, MB WAY / PSP payment links.
- Picking guides and sales-order documents implementation (schema
  must not preclude).

## Open questions

- NE provider mapping (see above).
- Whether `l10n_pt_doc_*` mixin fields become a cache over registry
  rows once FT/NC registration lands.
- Batch trigger surfaces: which of mass action / cron / period-close
  hook ships first.

## Tasks

- [x] Scaffold `l10n_pt_fiscal_document`: registry model, security,
      views (storage only)
- [x] `related_ref` (`fields.Reference`) replaces `settled_move_id`;
      FT/NC registry rows registered at invoice issuance
- [x] FaturaCerto adapter: invoice/credit-note registry rows at
      issuance
- [x] `create_fiscal_doc(vals, source=None)` + `_resolve_related_ref`
      fallback (later removed in favor of explicit sources); callers
      pass the source record, never `related_ref`; smart buttons and
      action domains include `cancel` rows
- [x] Source-side guards moved into `l10n_pt_account_fiscal_provider`:
      `write()` draft-reset block and `button_cancel` payment-entry
      guard on `account.move`, `unlink()` block on both
      `account.move`/`account.payment`; smart buttons (now on the
      provider mixin) and `_select_related_ref_models` extension
- [x] Remove the dormant `_l10n_pt_fiscal_document_*` hook contract
      from `account.move`/`account.payment` — superseded by the
      `l10n_pt.fiscal.provider` contract (provider methods on the
      provider model, resolved per source document); lifecycle tests
      rewritten as source-guard tests in the bridge module
- [x] Rename `l10n_pt_invoice_provider` →
      `l10n_pt_account_fiscal_provider`; models renamed to
      `l10n_pt.fiscal.provider`, `l10n_pt.fiscal.provider.record`,
      `l10n_pt.fiscal.provider.mixin`, `l10n_pt.fiscal.series`
- [x] FaturaCerto `_cancel_fiscal_document`: flip the linked registry row to
      `cancel` after a successful remote annulment (registry mirrors
      remote state)
