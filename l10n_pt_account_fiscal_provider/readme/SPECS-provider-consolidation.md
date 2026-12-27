# Provider framework consolidation — spec

**Status:** in progress
**Date:** 2026-12-24
**Scope:** `l10n_pt_fiscal_document`, `l10n_pt_account_fiscal_provider`,
`l10n_pt_sale_fiscal_provider`, `l10n_pt_stock_fiscal_provider`
**Related:** `readme/SPECS.md` (provider invoice PDF storage and annulment),
`l10n_pt_sale_fiscal_provider/readme/SPECS.md` (sales document versioning),
`l10n_pt_stock_fiscal_provider/readme/SPECS.md` (transport PDF behavior),
`readme/DEVELOP.md` (provider implementation contract and simplification
evaluation)

## Context

The fiscal provider framework grew one flow at a time. Invoice, receipt,
transport and sales PDF storage now solve the same registry problem in
different places. Sales stores hardened attachments on the registry row.
Account and stock create simpler source attachments through the provider mixin
and then link the registry row. Normal invoice PDFs are not consistently
linked from the registry row even though the invoice PDF spec already requires
one shared attachment. The divergence makes provider implementations harder
and risks losing the audit link when another adapter is added.

Consolidation must preserve the dependency direction documented in
`readme/DEVELOP.md`:

- `l10n_pt_fiscal_document` owns provider-independent registry, audit and
  attachment primitives.
- `l10n_pt_account_fiscal_provider` owns provider-aware orchestration.
- Sales and stock bridges adapt source lifecycle behavior.
- Provider adapters return bytes and remote state. They do not own Odoo
  attachment bookkeeping.

## Spec

### Consolidation slices

Consolidation is incremental. Each slice must keep the stable hook contract of
existing adapters. The planned order is:

1. unified registry PDF storage;
2. PDF pending/retry and safe download primitives;
3. result-based issuance registration;
4. shared cancellation orchestration;
5. issuance pre-flight and intent correlation.

The first two slices are specified in detail here. Later slices need their
own acceptance criteria before implementation.

### PDF-S1: unified registry PDF storage

`l10n_pt.fiscal.document` owns a storage primitive for the PDF of one registry
row. The primitive is the single implementation used by sales, account and
stock flows when they store a row-backed fiscal PDF.

The primitive contract is:

- Input is one registry row, one host record, a filename, PDF bytes and an
  optional binary field name.
- The registry row and host record are singletons.
- The bytes must be a `bytes` value starting with `%PDF-`. Other input is not
  stored.
- The primitive creates exactly one new `ir.attachment`. It never overwrites
  an existing attachment and never reuses the pre-annulment copy as the new
  version.
- The attachment is binary, private, has no access token, uses the
  `application/pdf` mimetype and belongs to the host or registry company.
- The attachment points at the host record through `res_model` and `res_id`.
  When a binary field name is supplied, `res_field` is set to it.
- The registry row's `pdf_attachment_id` points at the same created
  attachment. No duplicate copy is created for the registry row.
- The primitive returns the attachment.
- The primitive does not fetch bytes, choose the applicable row, retry a
  pending render, pin previews, merge PDFs or invalidate annulled copies.
  Those policies remain in the calling flow.
- Attachment creation uses a clean context. Client-supplied default values
  must not leak into privileged attachment bookkeeping.
- Access elevation is explicit at the call site. The primitive creates the
  attachment in the host record's environment and writes the registry-row
  link in the registry row's environment; it does not silently sudo. Callers
  that already operate on privileged registry rows keep that behavior.

Flow-owned host selection is preserved:

- invoices and credit notes attach the normal issued PDF to the source move
  with `res_field='invoice_pdf_report_file'`;
- annulled invoice and credit-note copies are plain attachments on the source
  move, never the detached field slot;
- receipts and transport documents are plain attachments on their source
  payment or picking;
- sales commercial documents remain plain attachments on the registry row,
  because sales registry access deliberately follows the source order.

Cache and reuse decisions are preserved:

- a row with `pdf_attachment_id` already set reuses it;
- receipts may still reuse a name-based cached attachment before downloading;
- merged multi-receipt print artifacts and draft-preview attachments are not
  row-certified PDF copies and remain outside this primitive.

On cancellation, the registry detaches and retains the row's old PDF for
audit. The accounting bridge contributes the invoice's field-backed copy
only if the row's remote ID matches the move's current fiscal document.
Accounting invalidates the move's PDF cache after detachment. Cancelling an
older row with its own PDF leaves the current invoice PDF and preview intact.

Provider response interpretation is preserved:

- account and stock fetches treat non-PDF bytes as an unavailable document;
- sales best-effort retrieval treats non-PDF bytes as “not downloaded yet”;
- the storage primitive is not responsible for deciding whether a provider
  response means pending, failure or invalid data.

### Acceptance criteria

1. Printing an issued provider invoice stores one PDF attachment on the move,
   backs `invoice_pdf_report_file` with it, pins it as the preview and links
   the fiscal registry row to the same attachment.
2. Printing a receipt stores the row PDF as one attachment on the payment and
   links the registry row to that same attachment.
3. Printing or issuing a transport document stores the row PDF as one
   attachment on the picking and links the registry row to that same
   attachment.
4. Issuing or retrying a sales commercial document stores the row PDF as one
   private attachment on the registry row, in the registry company, and links
   the row to it.
5. Repeating a print or retry with an already linked row does not create or
   download another copy.
6. Annulment behavior is unchanged: pre-annulment PDFs are detached and kept
   as audit artifacts, while annulled copies are stored as new attachments.
7. Existing provider adapters do not need new methods or changed public hook
   signatures.

### PDF-S2: pending/retry and safe download primitives

`l10n_pt.fiscal.provider` owns the provider-aware primitives for asynchronous
PDF rendering and provider-signed PDF downloads. These primitives centralize
policy without changing the stable adapter hooks `_get_fiscal_document_pdf`,
`_get_draft_document_pdf` or `_get_sale_fiscal_document_pdf`.

#### Pending-render signal and retry policy

A provider signals a still-rendering PDF by raising
`L10nPtPdfPendingError`. The exception is a `UserError` subclass, so existing
user-facing error handling still treats it as a clean user error.

The shared retry primitive contract is:

- input is one callable operation plus an explicit choice of whether the final
  pending signal is raised or converted to `None`;
- only `L10nPtPdfPendingError` is retried;
- other `UserError` subclasses, validation errors and unexpected exceptions
  are not retried as if they were rendering delays;
- the policy is bounded to four total attempts with a two-second delay;
- tests and controlled callers can override the delay with the
  `l10n_pt_pdf_retry_delay` context key;
- the primitive returns the first operation result and otherwise applies the
  caller's final-pending choice;
- the primitive does not fetch bytes, choose a provider endpoint, create
  attachments or swallow non-pending failures.

Flow-owned outcomes are preserved:

- invoice and receipt issuance polling is best-effort: after the bounded
  pending budget it returns without rolling back issuance;
- draft invoice previews propagate the final pending error so the user does
  not receive the uncertified render by mistake;
- transport issuance synchronization is best-effort: after the bounded
  pending budget the note simply has no provider PDF yet;
- sales issuance retrieval is best-effort, while the explicit sales PDF retry
  keeps its existing “not ready” user error when no PDF is attached.

Providers may map other transient provider states to
`L10nPtPdfPendingError` when retrying them is meaningful. Permanent
configuration, validation and authorization errors must remain ordinary
errors and must not be retried by the rendering budget.

#### Signed URL validation and download

The shared download primitive contract is:

- input is one provider-supplied URL;
- the URL must be a string without whitespace, control characters or
  backslashes;
- the URL must use plain HTTPS, no user-info and either no explicit port or
  port 443;
- the host name must use lowercase ASCII letters, digits, dots and hyphens;
- a query parameter named `api_key` in any case makes the URL invalid;
- provider-specific host trust is decided by the overridable
  `_l10n_pt_is_trusted_pdf_host` hook, whose default is false;
- the download never forwards provider API credentials, never follows
  redirects and uses a 15-second timeout;
- only an HTTP 200 response whose content is `bytes` beginning with `%PDF-`
  is returned;
- invalid URLs, untrusted hosts, network errors, non-200 responses and
  non-PDF responses return `None`;
- the primitive does not retry, raise flow-specific errors or create
  attachments.

InvoiceXpress consolidates its host policy in the account adapter: PDF URLs
may be on `invoicexpress.com`, an InvoiceXpress subdomain, or an Amazon S3
endpoint host. This keeps the policy independent of any particular bucket
name while rejecting arbitrary hosts. Account, sales and transport downloads
use the same policy because they share the same provider model.

Provider response interpretation remains flow-owned. A missing signed URL in
a successful InvoiceXpress PDF response may be treated as a pending render by
the sales adapter, as it is today. A syntactically invalid or untrusted URL
is a permanent download failure and must not be downloaded.

#### Acceptance criteria

1. A transport issuance whose provider twice signals the standard pending
   exception and then returns PDF bytes attaches the PDF to the issuance
   note without requiring a later print.
2. A permanent provider `UserError` during transport PDF synchronization is
   not retried through the pending-render budget.
3. Invoice, receipt, draft-preview, sales and transport pending/retry paths
   use the shared primitive and the shared four-attempt/two-second default.
4. A sales document whose PDF is pending at issuance can be retrieved by the
   explicit retry action once the provider render is ready.
5. A valid signed S3 URL is downloaded once with `timeout=15` and
   `allow_redirects=False`, and the resulting PDF is stored through the
   registry storage primitive.
6. Signed URLs using HTTP, user-info, a non-default port, an arbitrary host,
   or an `api_key` query parameter are never requested.
7. Non-PDF or non-200 signed-URL responses do not become attachments.
8. Existing adapter hook signatures do not change, and adapters remain
   responsible only for endpoint lookup plus provider-specific host trust.

### REG-S3: result-based issuance registration

*Superseded 2026-12-26: the split between `_register_issuance` and the
storage-only `create_fiscal_doc` collapsed into one `create_fiscal_doc`
API — fresh issuance is the default and `backfill=True` covers
migrations and historical imports.*

`l10n_pt.fiscal.document` owns one registration entry point for freshly
issued provider documents: `_register_issuance(result, source,
document_kind)`. It replaces the hand-built vals dictionaries, per-flow
validation and copy-pasted containment wrappers that invoice, receipt,
transport and sales registration each carry today. The low-level
`create_fiscal_doc` remains the sanctioned storage write for migrations
and historical imports; issuance flows no longer call it directly.

The adapter hook signatures do not change in this slice. Adapters still
self-register inside their issuance hooks, but they now pass the raw
provider result to the framework primitive instead of assembling and
defending registry values themselves. Moving registration out of the
adapters entirely — hooks returning results and a framework issuance
template registering them — is deferred to the issuance-orchestration
work because it requires the issuance-intent contract.

#### Accounting registration

The accounting bridge supplies the source, workflow kind, and date for
invoice and receipt registration. Invoice registration also takes the
total from the invoice. Receipt registration receives the amount of
that individual receipt, not the payment total.

InvoiceXpress reports the exact AT type, issued ID, number, preview URL,
and optional external reference. Normal issuance and recovery use the
same bridge methods. Registration still happens after the source
pointer is stored; the provider hooks and registry contract do not
change.

#### Result contract and validation

The primitive contract is:

- ``result`` is the adapter-provided dictionary describing one freshly
  issued remote document;
- ``doc_remote_id`` is required: it is coerced to a stripped string and an
  empty value is a validation error, because the registry cannot
  correlate or replay an unidentifiable remote document;
- ``name`` (the legal document number) is required for the same audit
  reason: an issued fiscal document without its number is an adapter
  contract violation, not a partial success;
- ``doc_type`` is required and adapter-provided, because the adapter
  chooses the provider document vocabulary; when the type has a known AT
  document class it must be consistent with the flow-fixed
  ``document_kind`` (invoice types for invoices, transport types for
  guides, working-document types for commercial documents, payment types
  for receipts), generalizing the sales bridge's kind check to every
  flow;
- ``document_kind`` itself is flow-fixed and never taken from the
  result;
- ``company_id`` is filled from the source when missing, and a
  contradictory value is a validation error;
- ``currency_id`` is filled from the source's currency when the source
  carries one, otherwise from the source company's currency;
- ``state``, ``related_ref``, ``pdf_attachment_id`` and ``id`` in the
  result are ignored: an issuance registration is always a new done
  document linked to the issuing source, and those fields are
  framework-owned;
- ``provider_account``, ``preview_url``, ``external_reference``,
  ``environment``, ``date`` and ``amount_total`` pass through as
  adapter-provided values, as do bridge-extension fields such as the
  sales payload hash;
- ``source`` is required and must be one record of a model listed in
  ``_select_related_ref_models``;
- issuance supplies explicit values for the registry's lifecycle and
  optional fiscal metadata without clearing context;
- a replayed row whose kind or related source contradicts the current
  issuance is a validation error, generalizing the sales bridge's
  post-registration checks.

Validation errors are never contained: they report an adapter contract
violation or provider misbehavior, and hiding them would silently lose
the audit trail the registry exists for. This tightens the account and
transport flows, where such violations are currently swallowed by the
containment wrapper.

#### Registry storage failure

Registry storage errors propagate like validation errors. An Odoo rollback
does not undo issuance at the provider; issuance retries rely on the
provider's idempotency contract. Only expected PDF download failures are
best-effort in the issuance PDF path.

#### Acceptance criteria

1. An invoice issuance registers a row whose company, currency, kind and
   source link are correct without the adapter passing ``company_id``,
   ``currency_id`` or ``document_kind``.
2. Registering an invoice result whose ``doc_type`` belongs to the
   transport class fails validation instead of creating a misclassified
   row.
3. A result without ``doc_remote_id`` or without a document number fails
   validation and surfaces to the user; it is never silently swallowed.
4. A ``default_`` context key for an explicitly supplied registry field
   does not override the registered value.
5. A replayed registration returns the existing row, and a replayed row
   linked to a different source raises a validation error.
6. A registry storage failure propagates to the caller; no successful
   local issuance is reported.
7. Sales registration keeps its existing user-facing behavior: missing
   identity, foreign linkage, kind mismatch and annulled replays raise
   the same clean errors.
8. Invoice, receipt, transport and sales flows no longer carry their own
   registration validation or containment wrappers, and adapter hook
   signatures are unchanged.

### CAN-S4: shared cancellation template

Cancelling a source record voids every issued remote document and
mirrors each registry row to ``cancel``. Today that orchestration is
copied into every adapter and every source flow:

- ``account.move.button_cancel``,
  ``account.payment._l10n_pt_void_documents`` and
  ``stock.picking.action_cancel`` /
  ``action_l10n_pt_cancel_documents`` each resolve the provider, guard
  the missing-adapter case, loop the remote void, store the cancel
  audit and refresh/detach PDFs with slightly different orderings.
- On the adapter side, InvoiceXpress repeats "iterate the source's
  ``done`` registry rows, void the remote document, mirror the row":
  once in ``_cancel_receipt`` for payments, once in
  ``_cancel_fiscal_document`` for pickings, and a third time inside
  each ``_cancel_fiscal_document_row`` for the single-row path.
- InvoiceXpress invoice cancellation does not iterate rows at all: it
  voids the remote document named by ``l10n_pt_doc_id`` and mirrors
  only the matching row, so a second ``done`` row on the same source
  would stay ``done`` and its remote document would be orphaned.

#### Design

The base provider owns a source-level cancellation template,
``_cancel_fiscal_document(document)``:

1. ``document.check_access("write")`` — the caller may cancel.
2. Collect the source's **own** ``done`` registry rows (``related_ref``
   equals the source itself, not extended refs such as a move's
   reconciled payments — those are guarded separately by
   ``button_cancel``).
3. For each row, call the existing row-level hook
   ``_cancel_fiscal_document_row(fiscal_document)``, which the adapter
   already implements as "void the remote document behind this row,
   idempotently, then mirror the row to ``cancel``". Row mirroring is
   ``l10n_pt.fiscal.document._record_cancellation``, which owns
   pre-annulment PDF detachment and derived-artifact invalidation.
4. When the source has no ``done`` rows, delegate to a new hook
   ``_annul_unregistered_document(document)`` for sources whose remote
   document exists but whose registry rows were lost or never written
   (the REG-S3 storage-failure gap). The default refuses the
   cancellation, so a provider that supports no cancellation at all
   still blocks instead of orphaning the remote document.

Consequences:

- Adapters implement **one** remote-void hook per row shape instead of
  two overlapping loops. InvoiceXpress keeps its
  ``_cancel_fiscal_document_row`` per row and adds
  ``_annul_unregistered_document`` for the rowless invoice/receipt
  fallback it already performs today.
- A provider that only implements ``_cancel_fiscal_document_row`` gains
  source-level cancellation for free; the stock adapter's
  ``_cancel_fiscal_document`` override disappears entirely.
- Row iteration now voids **every** ``done`` row of the source, not only
  the row behind ``l10n_pt_doc_id``. This is an intentional fix: the
  invariant "a cancelled source has no live remote fiscal documents"
  holds for re-issued and multi-document sources alike.
- Source flows keep their flow-owned bookkeeping: provider resolution
  and missing-adapter guards, cancel audit
  (``_l10n_pt_store_cancel_audit``), PDF detach/refresh and the
  super-call ordering all stay at the lifecycle boundary — only the
  per-source remote-void loop moves into the template.
- Sales is untouched: sales annulment is a versioned workflow with its
  own wizard and ``_void_sale_fiscal_document`` hook, not a source
  cancel.

#### Acceptance criteria

1. Cancelling a source with several ``done`` registry rows voids each
   remote document once, in row order, and mirrors every row to
   ``cancel``.
2. A source whose remote document exists but has no registry rows still
   voids the remote document through the adapter's rowless fallback.
3. A provider implementing only ``_cancel_fiscal_document_row`` gets a
   working source-level cancel without a ``_cancel_fiscal_document``
   override; a provider implementing neither refuses cleanly.
4. The remote-void hook is idempotent: an already-cancelled remote
   document is treated as voided and its row is still mirrored.
5. Cancel audit, PDF detach/refresh ordering and super-call ordering in
   each source flow are unchanged.
6. A remote failure mid-iteration stops the cancel before the local
   state changes; a retry after the partial void succeeds because the
   already-voided rows count as done.
7. Sales annulment behavior is untouched.

### ISS-S5: issuance pre-flight and intent correlation

Every issuance today reaches the provider through
``l10n_pt_create_document()``, which resolves the document type and
provider but carries no notion of *which* issuance attempt this is.
Two different situations are indistinguishable to the adapter:

- a **retry after a rollback** — the remote document was created and
  the local transaction died before storing it; the provider must
  replay the *same* remote document instead of minting a duplicate;
- a **deliberate additional document** — a delivery needing a second
  guide; the provider must mint a *new* remote document.

Provider idempotency keys are the mechanism that separates them, but
the adapter cannot derive the discriminator locally: anything written
to the database rolls back with the failed transaction. The only
durable, rollback-consistent signal is the registry itself: the count
of registry rows already linked to the source rolls back together
with the issuance, so recomputing it on retry yields the same value.

Invoice issuance already exploits this — the deterministic
``ODOO-<move.id>`` proprietary uid makes a repost replay the same
remote document, and receipts key on the payment/invoice pair.
**Transport issuance sends no idempotency key at all**: a rollback
retry of a guide POST mints a duplicate remote guide, and a second
guide intent cannot be told apart from the first one's retry.

#### Design

- The mixin owns **issuance pre-flight**: ``l10n_pt_create_document``
  resolves the type and provider (as today), calls the existing
  ``provider._check_document_before_issue(doc)`` hook centrally, and
  only then dispatches to ``_create_fiscal_document``. Flow-level
  pre-flight calls before the point of no return (``_post``,
  ``button_validate``) stay — they guard the business operation, the
  central call guards the issuance itself.
- The mixin computes the **issuance ordinal** — the Nth document this
  source ever issued: ``count(registry rows for the source's own ref)
  + 1``. Registry rows roll back with the transaction, so a retry
  recomputes the same ordinal; a deliberate additional issuance sees
  the previous rows and gets N+1. Cancelled rows still count — an
  annulled document consumed its ordinal.
- The ordinal travels in context as ``l10n_pt_issuance_ordinal``, the
  established channel for provider-facing call metadata (same as
  ``l10n_pt_doc_cancel_reason``). Hook signatures stay stable.
- The mixin computes it through ``_l10n_pt_next_issuance_ordinal()``;
  a provider helper ``_l10n_pt_issuance_ordinal()`` reads the context
  value, defaulting to ``1`` for call paths that bypass the mixin
  (recovery wizards, tests, custom code).
- InvoiceXpress transport payloads gain
  ``proprietary_uid = ODOO-<picking.id>-<ordinal>``: a rollback retry
  replays the same guide, a second guide mints a new one. Invoices keep
  ``ODOO-<move.id>`` (single-document source, ordinal is always 1) and
  receipts keep their per-pair key — both already correct.

#### Acceptance criteria

1. A first issuance reaches the provider with ordinal 1; each
   additional issued document raises it — the ordinal is the count of
   the source's registry rows plus one, including cancelled rows.
2. A retried issuance after a rolled-back attempt sends the same
   proprietary uid, so the provider replays the same remote document
   instead of minting a duplicate.
3. A deliberate second guide sends a different proprietary uid and
   creates a new remote document.
4. Issuance calls the provider's ``_check_document_before_issue`` from
   the central entry point, so flows that never added their own
   pre-flight call still get validation.
5. Adapter hook signatures are unchanged; calls that bypass the mixin
   default to ordinal 1.
6. Invoice, receipt and sales issuance behavior is unchanged.

## Alternatives considered

- **Keep storage in the provider mixin.** Rejected: the mixin depends on
  provider-aware source models, while sales already stores PDFs at registry
  level. The attachment itself is provider-independent once bytes exist.
- **Attach sales PDFs to the sales order.** Rejected: sales registry access
  intentionally follows order access, and the registry row is the certified
  versioned document. Moving the host would weaken that boundary.
- **Attach every PDF to the registry row.** Rejected: invoice field-backed
  PDFs must remain on `account.move` for core invoice PDF consumers, and
  source-level chatter preview behavior depends on the source host.
- **Make the primitive always sudo.** Rejected: silent elevation hides the
  security decision. Sales and registry lookup paths already elevate narrowly
  where their access model requires it.
- **Move retry and fetch policy into the storage primitive.** Rejected for
  PDF-S1: pending-render timing and error interpretation differ deliberately
  between issuance, print and sales retry flows. PDF-S2 centralizes that
  policy in separate provider-aware primitives instead.
- **Unify merged receipts and draft previews too.** Rejected: those artifacts
  are presentation artifacts, not the certified PDF of one registry row.
- **Keep a plain `UserError` as the pending signal.** Rejected: callers cannot
  distinguish a transient rendering delay from permanent validation or
  configuration errors without matching translated message text.
- **Retry every `UserError`.** Rejected: permanent provider errors would be
  repeated four times and would add latency without improving recovery.
- **Put the signed-URL host allowlist in the framework.** Rejected: safe host
  semantics are provider-specific. The framework owns transport safety and
  secure defaults; adapters own endpoint trust.
- **Keep the account adapter's unrestricted HTTPS host behavior.** Rejected:
  a provider response containing an arbitrary host would make Odoo connect to
  that host. InvoiceXpress already documents a narrower InvoiceXpress/S3
  trust boundary in the sales adapter.
- **Change the public PDF hook to return a status object.** Rejected for this
  slice: existing adapters use bytes/`None`/UserError, and stable hook
  signatures must not break.

- **Make issuance hooks return results and register them in a framework
  issuance template.** Deferred, not rejected: it is the cleaner end
  state, but it changes hook contracts and only makes sense together
  with the issuance-intent correlation work. REG-S3 centralizes
  validation, filling and containment while adapters keep self-registering.
- **Let adapters keep passing ``document_kind``.** Rejected: the kind is
  a property of the flow, not of the provider response. Trusting the
  result for it let a miswired adapter misclassify rows silently.
- **Centralize source-level audit and PDF refresh in the template.**
  Rejected for CAN-S4: the ordering around the local ``super()`` cancel
  differs deliberately per flow (payments detach merged artifacts per
  payment; invoices refresh after core detaches its own PDF slot). Only
  the per-source remote-void loop is identical, so only that moves.
- **Keep per-source adapter cancel methods.** Rejected: they
  re-implemented the same row iteration with divergent coverage — the
  account path mirrored only the ``l10n_pt_doc_id`` row while the stock
  path mirrored every row.
- **Iterate the source's extended document refs.** Rejected: a move's
  reconciled-payment receipts are guarded and cancelled through the
  payment flow, not the move's cancel; iterating them would double-void.
- **Persist an issuance-intent token.** Rejected: any database write
  rolls back with the failed transaction, so a retry cannot tell its
  token from a new intent. The registry row count is the only
  rollback-consistent discriminator.
- **Generate a random per-attempt uid.** Rejected: it survives neither
  rollback nor process restart, so retries mint duplicates — exactly
  what idempotency keys exist to prevent.
- **Let each adapter derive its own ordinal.** Rejected: the derivation
  is provider-independent (it reads the registry), and duplicating it
  per adapter recreates the divergence this effort removes.
- **Change ``_create_fiscal_document``'s signature.** Rejected: stable
  hook contracts are a hard requirement; context is the established
  channel for call metadata.
- **Contain unexpected registry storage errors.** Rejected: a failed audit
  write must surface instead of appearing successful.
- **Require ``provider_account`` in the result.** Rejected for now:
  account and transport adapters do not model the provider account yet.
  The field passes through when the adapter provides it, as sales does.
- **Validate ``preview_url`` host trust at registration.** Rejected for
  this slice: preview link trust is provider-specific like PDF host
  trust, and sales already validates its own permalinks. A shared hook
  can be added when a second provider needs it.

### Follow-up candidates (not adapter requirements)

- Standardize historical provider-account identity checks before acting on rows from accounts that may have changed.
- Standardize database- and source-scoped idempotency key material without standardizing provider headers or payloads.
- Consider shared test fixtures and configuration diagnostics when a second adapter repeats the same work.
- Transport now uses a stock bridge helper, following the accounting registration pattern. Sales versioning remains separate.

### InvoiceXpress account changes

The invoice, receipt and transport adapters resolve credentials from the
source company's current InvoiceXpress connection. Their issuance and
recovery paths do not record `provider_account`. The fallback after a
missing registry write has only the source's remote document pointer.
Sales already records and checks the account name before remote operations.

- Record the account that actually handled issuance or recovery for each
  new InvoiceXpress document. Preserve it alongside the latest source
  pointer as well, so a failed registry write does not lose that evidence.
  Keep the generic registry result contract unchanged for other providers.
- Verify the account before any historical PDF request or cancellation.
  A matching account may use rotated credentials. A known mismatch must
  stop before any remote request, without changing local fiscal state.
  Existing cached PDFs must remain accessible under existing access rules.
- Do not backfill `provider_account` from current company settings or
  infer it from a mutable provider record. An old row without evidence
  needs a verified reconciliation path before requiring the account on
  historical operations. Never retry a cancellation by trying other accounts.
- `provider_account` is part of the registry's uniqueness key. A verified
  recovery or reconciliation must preserve the existing audit row where it
  identifies the same document. It must not create a duplicate legacy row
  under a different account key.

Acceptance coverage should exercise a same-account operation after key
rotation, a changed-account refusal, a cached PDF after an account change,
and the missing-row and legacy-row cases. Use fake provider HTTP only.

The first rollout protects documents with a recorded account. Legacy
documents with no evidence continue to use the existing connection until
verified reconciliation is available. A known mismatch never takes that
compatibility path. Where an existing legacy row already matches the
source, exact type, remote ID and legal number, recovery keeps its
registry key rather than inserting a second row.

#### Legacy cancellation verification

- A system administrator with write access to the fiscal row and read
  access to its source can explicitly verify the currently connected
  account for an active legacy InvoiceXpress invoice, receipt, or guide.
  The source and row must belong to the same company. The action accepts
  no account, endpoint, or document identifier from the caller.
- The administrator confirms that the original account is connected.
  A read-only provider request must return the row's exact remote ID
  and legal number from its document-type endpoint. Save only the
  confirmed account name on the existing row. Do not replace conflicting
  evidence, merge duplicate rows, or change the source pointer.
- Cancellation stops before any HTTP request when the issuing account
  is unknown. A missing registry row may still use the recorded account
  on the matching source pointer; a rowless document without that
  evidence must be reconciled before Odoo can cancel it.
- Cached and uncached PDF behavior is unchanged in this slice.

#### Uncached PDF follow-up

- Require a verified issuing account before fetching an issued
  InvoiceXpress invoice, receipt, or transport PDF. Do not require it
  for a draft preview. Preserve cached PDFs and existing uncertified
  fallback behavior on native print actions.
- Allow verification on a cancelled legacy row for PDF retrieval.
  A locally cancelled row must match a cancelled remote document as
  well as the existing type, identifier, and legal number checks.
- Run the verification and cancellation workflow for legacy receipts
  and guides against fake HTTP, with a wrong legal number rejected
  before the correct response is accepted. Verification must not
  create a second fiscal row.

#### Receipts against issued invoices

- Before sending any partial-payment request for a payment, InvoiceXpress
  must establish that every invoice being receipted was issued on the
  connected account. Check all allocations before sending the first
  receipt. An unknown issuer requires the existing administrator
  verification; a different issuer requires the original connection.
- A refusal during automatic receipt issuance propagates to the payment
  registration transaction. A newly registered payment and its
  reconciliations do not survive the refusal. Do not change manual
  receipt policy, receipt amounts, numbering, or retry keys.
- This check is per payment, not a distributed transaction covering
  remote failures or multiple independent payments. Settlement state
  changes and invoice corrections are outside this slice.

#### Correction references and post-commit settlement

- When a credit or debit note links an InvoiceXpress original by remote
  ID, require the original's issuing account to match the connected
  account. Check before remote issuance or provider draft rendering.
  Keep series inheritance and raw references to external invoices.
- Post-commit settlement must not send a remote state change when the
  issuer is unknown or different. Log the refusal without undoing the
  local reconciliation. Do not add an automatic replay mechanism.

#### Remote drafts

- Record the account and endpoint type when creating an InvoiceXpress
  draft. Refresh or finalize a saved draft only if both match. Otherwise
  create a fresh draft or document on the connected account without
  acting on the old ID. Never infer the owner of an older draft.
- Cancel or delete locally even if the draft cannot be safely cleaned up.
  Delete remotely only under the draft's recorded account and endpoint.
  Use the same credentials for draft creation or refresh and its PDF.

### Shared provider workflow tests

Each fiscal-provider base addon supplies opt-in workflow tests for its own
business documents. Adapter test cases pass a configured provider record
and a real, ready-to-use source fixture. They fake external transport only;
the workflow runs the normal Odoo actions, provider hooks and registry writes.
Use explicit test methods in the adapter's existing Odoo test class so
collection does not depend on inherited test discovery. A base addon can
run its own tests without installing any adapter.

- Account: posting registers one invoice with the configured provider and
  the same legal identity as the move. A payment registered against an
  issued FT produces one linked receipt with the settled amount. Test
  invoice cancellation through the move and receipt cancellation through
  the fiscal document, preserving each audit row.
- Sales: issuing and cancelling a confirmed order's pro forma changes its
  fiscal registry row without cancelling the order.
- Stock: validating a delivery issues one guide; explicit issuance adds
  a distinct guide and advances the picking pointer. Cancelling the fiscal
  documents keeps the picking done and preserves both audit rows.

InvoiceXpress runs all four workflows through its existing provider
fixtures. Adapter-specific HTTP assertions and framework failure-path
tests remain separate. Adapters opt in only to workflows they support;
unsupported workflows are not silently skipped inside shared assertions.

When an adapter already tests the same successful workflow, keep its
distinct endpoint, payload or issuance-key checks in the adapter's shared
workflow test rather than repeating the fixture and business actions.
Keep separate cases for different entry points, failure paths and policies.

#### Workflow test tasks

- [x] Add the base workflow helpers and connect the InvoiceXpress test cases.
- [x] Document how an adapter opts in, and verify Odoo collects and runs all
  four cases on a test database.

## Tasks

- [x] Add acceptance coverage for registry-linked invoice PDF storage and
  sales hardened registry storage.
- [x] Implement the registry PDF storage primitive in
  `l10n_pt_fiscal_document`.
- [x] Migrate invoice, receipt, transport and sales row-backed PDF storage to
  the primitive.
- [x] Run focused and affected-module tests.
- [x] Review the diff, including attachment access and sudo use.
- [x] Add acceptance coverage for the standard pending signal, permanent-error
  non-retry and signed-URL rejection.
- [x] Implement the shared pending exception, retry primitive and secure
  signed-URL download primitive.
- [x] Migrate invoice, receipt, draft-preview, sales and transport PDF retry
  paths to the shared primitive.
- [x] Consolidate InvoiceXpress signed-URL host trust and migrate account,
  sales and transport downloads.
- [x] Run focused and affected-module tests for PDF-S2.
- [x] Review the PDF-S2 diff, including URL validation, credential handling
  and retry containment.

- [x] Add acceptance coverage for result-based registration: framework
  filling, kind/type consistency, missing identity, context stripping,
  replay consistency and storage-failure containment.
- [x] Implement `_register_issuance` in `l10n_pt_fiscal_document`.
- [x] Migrate invoice, receipt, transport and sales registration to the
  primitive and remove their hand-built validation and wrappers.
- [x] Run focused and affected-module tests for REG-S3.
- [x] Review the REG-S3 diff, including privileged writes, context
  sanitization and containment boundaries.

*REG-S3 superseded 2026-12-26: `_register_issuance` and the storage-only
`create_fiscal_doc` merged into the single `create_fiscal_doc` API with
`backfill` mode (see the note under REG-S3 above).*

- [x] Add acceptance coverage for the cancellation template: multi-row
  iteration, rowless fallback, row-hook-only provider support,
  idempotent remote voids and mid-iteration failure retry.
- [x] Implement the `_cancel_fiscal_document` template and
  `_annul_unregistered_document` hook on the base provider.
- [x] Migrate InvoiceXpress account and stock cancellation to the
  template and delete the duplicated row-iteration loops.
- [x] Run focused and affected-module tests for CAN-S4.
- [x] Review the CAN-S4 diff, including access checks, idempotency and
  the all-rows mirroring semantics change.

- [x] Add acceptance coverage for the issuance ordinal: first/additional
  issuance ordinals, cancelled rows counting, rollback retry replaying
  the same proprietary uid and central pre-flight dispatch.
- [x] Implement the ordinal derivation and central pre-flight call in
  `l10n_pt_create_document` plus the `_l10n_pt_issuance_ordinal`
  provider helper.
- [x] Add the transport `proprietary_uid` to the InvoiceXpress payload
  and adapt the test mock's uid parsing.
- [x] Run focused and affected-module tests for ISS-S5.
- [x] Review the ISS-S5 diff, including ordinal derivation correctness
  and hook-signature stability.
