# InvoiceXpress document series — spec

**Status:** in progress — synchronization implemented
**Date:** 2026-12-22 (updated 2026-12-24)
**Scope:** `l10n_pt_account_invoicexpress`,
`l10n_pt_stock_invoicexpress`, with framework adjustments in
`l10n_pt_account_fiscal_provider` and `l10n_pt_stock_fiscal_provider`
**Related:** `l10n_pt_account_fiscal_provider/readme/SPECS-document-series.md`
(series framework contract), `l10n_pt_account_invoicexpress/readme/SPECS.md`
(InvoiceXpress adapter behavior),
`l10n_pt_stock_fiscal_provider/readme/SPECS.md` (stock fiscal documents)

## Context

Invoice posting keeps local preflight checks before posting. A pinned
InvoiceXpress series is validated remotely once per issuance attempt,
before any remote invoice draft is created or updated. The live lookup
uses the same account configuration as the issuance request. An
unavailable series aborts issuance rather than using the account default.
An explicit draft preview validates its series independently.

InvoiceXpress documents are currently issued on the provider account's
default series. Odoo users cannot choose another registered series,
even though InvoiceXpress supports series selection.

The fiscal-provider framework already provides most of the generic
machinery:

- a local `l10n_pt.fiscal.series` mirror;
- document-level series pickers;
- journal and operation-type default pins;
- issuance-time validation hooks;
- a provider sync contract.

The InvoiceXpress adapter does not implement that contract yet.

The current InvoiceXpress adapter uses the legacy v2 endpoints. This
feature should not require a general migration to API v3.

## Design direction after review

### Series selection is optional

If no series is selected, the InvoiceXpress account default is used.
This preserves the current behavior and avoids blocking existing
drafts or operational flows after the upgrade.

A selected series is an explicit override. It must be validated and
honored. An invalid selected series must never silently fall back to
the account default.

### Series are document-type specific

InvoiceXpress presents one series name as a collection, but the v2 API
exposes independent sequences and AT validation codes per document
category. For example, invoices, credit notes, receipts and transport
guides each have their own current sequence id and validation code.

Odoo must not treat the collection as a universal series usable for
every document type. An invoice series must not be selectable for a
transport guide, and a transport series must not be selectable for an
invoice.

The local mirror therefore represents one document-type-specific
sequence inside the InvoiceXpress series collection. It does not
represent the whole collection as an untyped global series.

## Implementation experiments

These points are underdocumented adapter details. They are resolved by
experimentation during implementation, not by a separate preliminary
sandbox phase. The implementation must record the observed behavior in
this spec when the answer affects the final design.

### 1. Which sequence id must be sent at issuance?

An InvoiceXpress v2 sequence row has a collection-level `id` and
category-specific fields such as `current_invoice_sequence_id`,
`current_credit_note_sequence_id`, `current_receipt_sequence_id` and
`current_transport_sequence_id`.

The create-document APIs accept `sequence_id`, but the documentation
does not say whether callers must send:

1. the collection-level `id`, or
2. the category-specific `current_<type>_sequence_id`.

The implementation must not guess. While implementing the adapter,
exercise draft documents of at least FT/FR/NC types and compare the
resulting remote series. Record the observed contract here.

### 2. How is a resolved receipt series transmitted?

Receipt series resolution is generic framework behavior, not an
InvoiceXpress-specific product decision. The only provider-specific
question is how the already-resolved RG series is transmitted.

InvoiceXpress v2 receipt creation uses
`POST /documents/<id>/partial_payments.json`. Its documented series
field is `partial_payment.serie`, a series name, not `sequence_id`.

The proposal is to send the resolved series name in
`partial_payment.serie`. Experiment during implementation to confirm
that the field is honored. If it is ignored or unreliable, test whether
the endpoint accepts an undocumented sequence identifier before
considering explicit receipt-series transmission unsupported.

A silent fallback to the account default is not acceptable after the
framework resolved an explicit receipt series. When no explicit series
is resolved, the field is omitted and the provider default is intended.

### 3. How do remote draft previews interact with series changes?

Draft print previews are mirrored to InvoiceXpress as remote draft
documents. The selected series may change after that draft was created.

Possible behaviors are:

1. include the selected series in remote draft creation and update;
2. update the draft with the selected series immediately before
   finalization;
3. recreate the remote draft when InvoiceXpress cannot change its
   series.

The preferred implementation is the simplest one that guarantees the
final certified document uses the selected series. Experiment during
implementation to determine whether updating a draft's sequence is
supported.

## Spec

### API version scope

- Implement this feature against the InvoiceXpress v2 API currently
  used by the adapter.
- Do not migrate invoices, receipts, guides, clients, taxes or PDF
  retrieval to v3 as part of this feature.
- Document the v2 sequence contract in the specs. The existing v3
  research remains useful background but is not the implementation
  contract.

### Series synchronization

- Implement `l10n_pt.fiscal.provider._sync_document_series()` for
  InvoiceXpress.
- Use the v2 `GET /sequences.json` endpoint.
- For each remote sequence collection, inspect every supported
  document category independently.
- Create one `l10n_pt.fiscal.series` mirror for each eligible
  document-type-specific sequence:
  - `provider_id`: the InvoiceXpress provider record;
  - `company_id`: the current company;
  - `remote_code`: a composite key identifying the collection and the
    AT document type, for example `<collection-id>:FT`;
  - `code`: the InvoiceXpress `serie` name;
  - `doc_type`: the AT document type of the category;
  - `name`: the series name plus the document-type label, for example
    `2026 (FT)` or `2026 (RG)`;
  - `metadata`: the remote collection id, category, category-specific
    sequence id, validation code and the complete remote sequence row.
- Do not create mirror rows for categories that are unregistered or
  ineligible.
- A category is eligible only when:
  - its category-specific sequence id exists;
  - its validation code is a real AT validation code.
- Empty, `N/D` and `N/A` validation codes are not eligible.
- New mirror rows start active.
- Rows missing from a complete provider response, or whose category is
  no longer eligible, are deactivated rather than deleted.
- Sync remembers when it deactivated a row because the remote series or
  category became unavailable. If that category becomes eligible again,
  sync reactivates the row automatically.
- A row manually deactivated by a user stays inactive. Automatic
  reactivation only repairs rows deactivated by synchronization; it
  does not override the local operator choice.
- Sync remains explicit. There is no automatic sync at issuance,
  module upgrade or scheduled intervals.
- Creating or AT-registering series from Odoo is out of scope. Series
  management stays in InvoiceXpress.

The composite `remote_code` is deliberate. The underlying
`current_<type>_sequence_id` can change when the remote sequence is
renewed, while the local mirror must remain the stable object selected
on journals and documents. The live category-specific sequence id is
resolved again at issuance.

### Supported document categories

The category mapping is:

| AT type | InvoiceXpress category field prefix |
| --- | --- |
| FT | `invoice` |
| FR | `invoice_receipt` |
| FS | `simplified_invoice` |
| NC | `credit_note` |
| ND | `debit_note` |
| RG | `receipt` |
| GT | `transport` |
| GR | `shipping` |
| GD | `devolution` |

For a document type, the corresponding remote fields are:

- `current_<category>_sequence_id`;
- `current_<category>_validation_code`;
- `current_<category>_number`.

### Optional-selection capability

The framework currently uses `_supports_document_series(document)`
both to show the picker and to make the series mandatory at issuance.
Those are separate concerns.

Add a framework contract method along these lines:

- `_supports_document_series(document)` — the provider can issue the
  document on a chosen series. This controls picker visibility.
- `_requires_document_series(document)` — an empty series is an
  issuance error. The default preserves the existing behavior for
  providers already using the framework.

InvoiceXpress implements the first as true for supported document
types and the second as false. Empty then means the InvoiceXpress
account default, matching the product decision above.

The framework enforcement points must use the requirement capability,
not merely picker support:

- invoice posting;
- automatic receipt issuance at reconciliation;
- manual and print-triggered receipt issuance;
- transport guide validation and manual issuance.

FaturaCerto-style mandatory behavior remains unchanged.

### Selection and document-type checks

- Journal pins keep their existing typed-series domains.
- Operation-type pins keep their existing typed-series domains.
- Untyped global series are not needed for InvoiceXpress and are not
  part of this design.
- Odoo does not model FT and FR as different invoice objects: both are
  ordinary customer invoices. The invoice picker therefore keeps the
  framework's generic invoice-family behavior and offers FT and FR
  series on customer invoices.
- The typed FT/FR series pick is the per-document override. Picking an
  FR series makes that particular document an invoice-receipt; picking
  an FT series makes it an invoice, even when the sales journal's
  InvoiceXpress default is different. The journal configuration only
  supplies the document type when no typed series is selected.
- FS remains the journal-configured invoice type when no series is
  selected. If an FT/FR series is explicitly selected on such a draft,
  the typed pick intentionally overrides the journal default.
- Credit notes and debit notes use their exact NC/ND series types.
- A series whose `doc_type` does not match the document's derived AT
  type must never be used.
- RPC writes can bypass form domains, so the provider must repeat this
  check at issuance.

### Series resolution at issuance

- If no series is selected:
  - omit the series fields from the provider payload;
  - let InvoiceXpress apply the account default;
  - perform no series validation.
- If a series is selected:
  - resolve it through `document._l10n_pt_doc_series_for(doc_type)`;
  - verify its provider, company and exact `doc_type`;
  - revalidate it against the live InvoiceXpress API;
  - require the matching document category to still be eligible;
  - resolve the live category-specific sequence id;
  - raise a `UserError` before any remote document is created or
    finalized when validation fails.
- A stale or invalid selected series must never silently fall back to
  the InvoiceXpress account default.
- The resolver returns both:
  - the sequence identifier needed by the create-document payload;
  - the series name needed by the receipt payload.

### Invoice, invoice-receipt, simplified invoice, credit note and debit note

- Invoice-type document payloads include `sequence_id` only when a
  series is selected.
- The same rule applies to normal creation and to finalizing an
  existing remote draft.
- The issued remote document must belong to the selected series. If
  the API response does not expose enough information to verify this,
  the sandbox spike must define the strongest practical validation.
- An unregistered or mismatched category must fail with a user-facing
  message naming the series, document type and document.

### Payment receipts

Receipt series resolution for InvoiceXpress lives in this adapter:
`_send_receipt` resolves the RG counterpart of each liquidated
invoice's recorded series through `_invoicexpress_collection_series`
and transmits the live série name.

- A receipt liquidating an invoice uses the RG counterpart of that
  invoice's series family. For InvoiceXpress, the series family is the
  shared InvoiceXpress series name: `2026 (FT)` on the invoice resolves
  to `2026 (RG)` on the receipt.
- The resolution is per liquidated invoice. A payment settling invoices
  from different series families can therefore produce receipts on
  different RG series.
- If the liquidated invoice has no explicit series, no explicit RG
  series is resolved. The series field is omitted and InvoiceXpress
  applies its normal default behavior.
- If the liquidated invoice has an explicit series but no eligible RG
  counterpart, issuance must fail with a user-facing error rather than
  silently use an unrelated series.
- A receipt unrelated to any invoice falls back to the RG series pinned
  on the payment's bank journal.
- The payment-registration wizard must not let a payment-level manual
  choice override the series family of the invoices being liquidated.
  Any payment-level picker is only relevant to standalone receipts.
- The InvoiceXpress receipt request transmits the resolved RG series
  using the mechanism established by implementation experimentation.
- InvoiceXpress receipts are currently always created as payments on
  provider invoices, so the standalone-payment fallback is framework
  behavior rather than an InvoiceXpress feature commitment.
- If InvoiceXpress cannot reliably transmit an explicitly resolved
  receipt series, the spec must be amended before implementation.
  Silent use of the account default after resolution is not acceptable.

### Transport guides

- Transport guide payloads include `sequence_id` only when a series is
  selected.
- Operation-type pins prefill pickings as they do for other providers.
- A picking-level choice overrides the operation-type pin.
- GT, GR and GD each validate their own remote registration category.
- If no series is selected, the guide uses the InvoiceXpress account
  default.
- Transport series support must not be enabled before guide payloads
  honor the selection.

### Upgrade and rollout

- No migration script may call the InvoiceXpress API.
- Existing drafts continue to use the InvoiceXpress account default
  unless users select a series.
- After deployment, the administrator may:
  1. confirm the series are created and AT-registered in InvoiceXpress;
  2. run the series sync in Odoo;
  3. pin optional default series on sales journals and operation types;
  4. override the series on individual documents when needed.
- Configuration documentation must replace the current statement that
  Odoo does not send a series and always uses account defaults. The
  accurate statement is that Odoo uses account defaults unless a series
  is explicitly selected.

## Alternatives considered

### Make series selection mandatory

Rejected after review.

InvoiceXpress already has account-level default series. Mandatory
selection would block existing flows after the upgrade without adding
fiscal correctness: the provider default is itself a registered series.
The important guarantee is that an explicit Odoo selection is honored,
not that every document carries one.

### Treat InvoiceXpress series as untyped global series

Rejected after review.

Although the series name is a collection shared by several document
categories, the underlying sequences and AT validation codes are
document-type specific. Treating the collection as universal would let
a series registered only for invoices look selectable for transport
guides. Typed mirrors model the legal and provider behavior correctly.

### Migrate the adapter to API v3 first

Rejected for this feature.

The v3 sequence API is cleaner, but a full adapter migration would
touch invoices, receipts, guides, customers, taxes, PDF retrieval,
error handling and date formats. It would make series support a much
larger and riskier project. In addition, the documented v3 partial
payment contract does not expose a receipt series selector, while v2
documents `partial_payment.serie`.

### Create and register series from Odoo

Rejected for v1.

InvoiceXpress series creation and AT registration involve account
credentials, asynchronous provider behavior and legal configuration
owned by the accountant. This feature is limited to synchronizing and
selecting series already managed in InvoiceXpress.

## Implementation observations

Recorded while implementing, per the spec's experimentation rule.

### Issuance payload (done for accounting documents)

- The series pick overrides the document type through the framework's
  existing rederivation pipeline: the adapter's `_get_document_type`
  reads the typed pick and the framework's write hook rederives the
  stored type on every series write, so the picker, the stored type
  and the payload can never disagree in the normal flow.
- `_resolve_document_sequence_id` validates provider, company and
  exact document type, then revalidates against the live API with a
  single-sequence `GET /sequences/<collection-id>.json` — endpoint
  confirmed against the sandbox. The live category sequence id, not
  the mirrored one, is what reaches the payload; a category that lost
  its AT registration fails issuance naming the series, the document
  type and the document, before any remote document is created.
- The validation runs in `_check_document_before_issue` (pre-posting)
  and again inside the payload build (issuance); both paths enforce
  the same rules, as the provider contract requires. Draft previews
  carry the series too — the experiment showed the remote draft
  honors `sequence_id` from creation, so no recreate path is needed.
- Credit notes reuse the same path: NC series resolve against the
  credit-note category, and the type-mismatch guard is exercised with
  direct mirror manipulation in the tests.

### API experiments against the live sandbox (2026-12-24)

1. **Which sequence id at issuance — resolved.** The create-document
   APIs require the *category-specific* `current_<type>_sequence_id`.
   Proof: an invoice-receipt draft posted with the collection-level id
   of series OSI-A (6126570) is rejected with 422 *"A série não
   corresponde ao tipo de documento"*, while the same payload with the
   FR category sequence id (6126572) creates the draft. The collection
   id coincides with the invoice-category sequence id on every series,
   which is why the distinction is invisible for plain invoices.
2. **Receipt series transmission — resolved.** `partial_payment.serie`
   is honored. A payment carrying `serie: "B2CEU"` on an invoice of the
   default series produced receipt `B2CEU/1` with
   `sequence_id: 2639005` — exactly B2CEU's `current_receipt_sequence_id`
   — while a payment without the field numbered on the account default
   (`OSI-A/31`). The receipt response exposes its `sequence_id`, which
   serves as a verification anchor.
3. **Remote drafts and series changes — resolved.** A remote draft
   created without a series can be moved onto a chosen series by a
   full-body PUT carrying `sequence_id` before finalization; the
   finalized document numbered on the chosen series (`B2CEU/1`). The
   update endpoint requires the complete document body — a partial PUT
   fails with *"Elemento items não fornecido"*. Implementation
   consequence: include `sequence_id` in every create/update payload
   from the start; no recreate path is needed. Drafts report
   `sequence_number: "rascunho"` and expose no sequence id, so the
   series is only verifiable after finalization through
   `inverted_sequence_number` / `sequence_id` in the response.

### Synchronization (done)

- Implemented against the v2 `GET /sequences.json` endpoint, as the
  spec mandates — no v3 migration. The response shape matches the
  documented contract: one row per collection, with per-category
  `current_<category>_sequence_id` / `_validation_code` / `_number`
  triplets.
- Mirror rows are typed: `remote_code` is `<collection-id>:<doc-type>`,
  `code` the série name, `name` the suffixed `2026 (FT)` form, and
  `metadata` carries the collection id, category, live category
  sequence id, validation code and the complete remote row.
- Eligibility excludes empty, `N/D` and `N/A` validation codes and
  missing category sequence ids, exactly as specified.
- The sync-deactivation bookkeeping stores a `sync_deactivated` flag
  in the row metadata. The flag is only ever present on rows currently
  inactive because of synchronization: eligible-category writes always
  rewrite metadata fresh, so an active row can never carry a stale
  flag. Known benign corner: if an operator reactivates a
  sync-deactivated row and deactivates it again *between two syncs*,
  the next sync cannot distinguish that from an untouched
  sync-deactivated row and reactivates it once. The failure is
  one-shot and self-healing — the reactivation rewrite drops the flag,
  so the operator's next manual deactivation sticks permanently.
- Framework UI repairs that were blocking any first sync: the series
  list header Sync button lacked `display="always"`, so on an empty
  list — exactly the state needing the first sync — the button could
  never render; and there was no per-provider entry point. The list
  button is now always visible and the provider form carries its own
  Sync Series button calling the new public
  `action_l10n_pt_sync_series`.
- `_sync_document_series` resolves credentials without a journal: the
  adapter's call plumbing was split into `_provider_config` /
  `_call_provider` / `_call_config`, with `_call` kept as the thin
  journal-based wrapper for document endpoints.

### Receipts and transport guides (done)

- Receipt series resolution is adapter-owned: `_send_receipt` reads
  the liquidated invoice's recorded series, takes its collection id
  from the series family pointer (or the legacy metadata fallback)
  and resolves the active `<collection>:RG` mirror through
  `_invoicexpress_collection_series`. No series on the invoice
  resolves nothing (provider default); an explicit series whose
  collection has no active RG counterpart raises before any receipt
  is created.
- Transmission uses `partial_payment.serie` carrying the *live* série
  name read from the revalidated collection — not the mirrored code —
  so a remote rename cannot desynchronize the payload.
- The payment-registration wizard's series picker was removed per the
  spec: the wizard always liquidates invoices, where a payment-level
  choice is exactly what must never override the family.
- Guides reuse the same resolver: `_resolve_document_sequence_id` now
  sources credentials through `_l10n_pt_fiscal_series_source` — the
  journal for invoices, the operation type for pickings — so the live
  validation and payload injection are one implementation.
- Support capability activates per model in the module owning the
  model: account moves in the account adapter, pickings in the stock
  adapter.

## Tasks

- [x] During implementation, experiment with the InvoiceXpress API and
      record the observed sequence-id, receipt-series and remote-draft
      behavior in this spec.
- [x] Display typed series mirrors with the document-type suffix,
      for example `2026 (FT)`.
- [x] Framework spec/tests: optional series selection is distinct from
      series capability. Receipt series resolution remains pending
      below.
- [x] Framework implementation: the requirement capability —
      `_requires_document_series` defaults to the support capability,
      preserving mandatory behavior, and the posting enforcement gates
      on it. Per-invoice receipt-series resolution remains pending
      below.
- [x] InvoiceXpress tests/mock: sequence list fixtures and user-story
      tests for typed series synchronization.
- [x] InvoiceXpress implementation: `_sync_document_series()`.
      `_supports_document_series()` is deliberately still inactive:
      the picker must not appear before issuance payloads honor the
      selection, so capability activation lands together with payload
      sequence resolution below.
- [x] InvoiceXpress tests: invoice, invoice-receipt override, credit
      note and receipt user stories, including provider-default
      behavior when no series is selected, the per-invoice series
      family transmission, the mixed-family payment, and the failure
      when the family has no registered RG counterpart.
- [x] InvoiceXpress implementation: payload sequence resolution and
      validation for accounting documents — `_get_document_type` is
      series-aware (typed invoice-family picks override the journal
      type), `_supports_document_series` activates the picker for
      sale documents, `_requires_document_series` is False, and the
      payload carries the live category sequence id after revalidation.
- [x] Stock InvoiceXpress tests: picking series pick, provider-default
      behavior and blocked validation on an ineligible series.
      Operation-type pins and mismatch dropping are framework behavior
      already covered in the stock base suite.
- [x] Stock InvoiceXpress implementation: guide payload sequence
      resolution and support capability.
- [x] Update `CONFIGURE.md`, translations and generated documentation.
      Module versions are bumped at release time.
- [x] Validate with module test suites, pre-commit and a fresh staging
      database.
