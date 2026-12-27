## Sales fiscal provider developer guide

This supplement describes the provider contract for fiscal sales documents:
quotations, pro-forma invoices and order notes issued from `sale.order`.

Read the
[base fiscal provider developer guide](https://github.com/OCA/l10n-portugal/blob/20.0/l10n_pt_account_fiscal_provider/readme/DEVELOP.md)
first. It covers provider registration, cooperative `self.code` dispatch,
security, idempotency, PDF rules and testing. This file only adds the sales
family contract.

This is the developer documentation fragment for the module. The generated
`README.rst` and `static/description/index.html` are derived artifacts; edit
this fragment, not those files.

### Scope

The sales bridge supports the AT commercial document family:

- OR - quotation;
- PF - pro-forma invoice;
- NE - order note.

A provider does not have to support every type. For example, InvoiceXpress has
no order-note endpoint, so its adapter maps a confirmed order's NE request to
an OR estimate instead of exposing NE.

Sales orders do not use the account mixin identity fields. A sales order can
have a sequence of fiscal versions in `l10n_pt.fiscal.document`; there is no
single `l10n_pt_doc_id` pointer on the order.

A split provider implementation typically depends on the sales bridge and on
its account adapter, which owns the provider code declaration, credentials and
API plumbing:

```python
"depends": ["l10n_pt_sale_fiscal_provider", "l10n_pt_account_myprovider"]
```

A self-contained provider can instead declare everything in one addon. Keep the
same cooperative dispatch rules either way.

### What the sales framework owns

The bridge already owns these parts of the lifecycle:

- resolves the provider configured on the order company;
- decides which report represents which commercial type;
- computes whether issuance is available;
- serializes concurrent history changes on the order;
- computes the payload hash before issuance;
- detects whether the latest active document still matches the order;
- registers the adapter's issuance result through the shared
  `create_fiscal_doc` API, which validates identity, fills
  company/currency/kind and checks that the row belongs to the order and is
  active;
- fetches, validates, attaches and reuses the provider PDF;
- applies the quotation issuance policy to print and send flows;
- collects the cancellation reason and writes the sales-specific cancellation
  audit fields;
- clears the PDF and preview link when a sales document is cancelled.

The adapter must not duplicate those tasks. In particular, it must not create
registry rows or PDF attachments itself in the sales flow.

### Sales provider hooks

Implement these hooks on `l10n_pt.fiscal.provider` using the cooperative
`self.code` guard described in the base guide.

| Hook | Default | Contract |
| --- | --- | --- |
| `_is_available(config_record)` | `False` | Core hook. Handle `sale.order` as the configuration record, checking the provider-account link and credentials needed for that order. Delegate journals, operation types and other record models to `super()`. Must be cheap and API-free. |
| `_get_sale_document_types(order)` | `()` | Return the AT commercial types the provider can issue for this order. Must be cheap and API-free. |
| `_get_sale_document_type(order, report_name)` | Framework report/state mapping | Override only when the provider cannot represent the generic type or has a provider-specific mapping. Call `super()` for other providers and source models. |
| `_get_sale_payload(order, doc_type)` | `None` | Return a canonical JSON-serializable payload representing the fiscal content. Return `None` only when the provider cannot describe it. |
| `_issue_sale_fiscal_document(order, doc_type)` | Raises | Create and finalize one remote sales document and return registry values. Does not write to the registry directly. |
| `_get_sale_fiscal_document_pdf(order, fiscal_document)` | Falls back to generic PDF hook | Return PDF bytes for this exact registry row, or `None`. |
| `_void_sale_fiscal_document(order, fiscal_document, reason)` | Raises | Cancel this exact remote document or raise. Must be idempotent when the remote state can be confirmed. |

#### Document type mapping

The framework's generic mapping is report-driven:

- the quotation report is OR while the order is draft or sent;
- the quotation report is NE once the order is confirmed;
- the pro-forma report is PF.

An adapter may remap a type it cannot support. InvoiceXpress maps NE to OR
because it has no order-note endpoint. Do not expose a type in
`_get_sale_document_types` unless issuance can really produce it.

#### Payload and hashing

`_get_sale_payload` controls versioning. The framework serializes it with
sorted keys and stores its SHA-256 hash on the registry row.

Include every value that changes the fiscal content of the remote document:

- business reference and customer reference;
- invoice-address identity and fiscal data;
- line products, descriptions, quantities, prices, discounts and taxes;
- exemption-reason data;
- currency-relevant content if the provider supports several currencies.

Do not include volatile values that are not fiscal content, such as request
times or remote IDs. Building the payload may validate the order and raise
`UserError`; the framework intentionally builds it before any remote call.

Return `None` only when a canonical payload cannot be built. The framework
then reuses the existing document forever instead of risking a new provider
number on every print.

#### Issuance result

`_issue_sale_fiscal_document(order, doc_type)` must create and finalize the
remote document, confirm the final state, and return a dictionary of registry
values.

Required values:

- `doc_remote_id`: stable provider document identifier as a string;
- `provider`, `provider_account`: provider code and external account name
  used to issue the document;
- `name`: human-readable legal document number.

Expected values when available:

- `date`: issue date;
- `preview_url`: ordinary HTTP(S) backoffice link without credentials;
- `external_reference`: business reference or idempotency reference;
- `atcud`: ATCUD returned by the provider;
- `environment`: sandbox or production marker.

The framework sets or overrides the source-owned values itself:

- `company_id`;
- `doc_type`;
- `document_kind = "commercial"`;
- `currency_id` and `amount_total` from the order;
- `state = "done"`;
- `payload_hash`;
- `related_ref` through `source=order`.

Do not return `payload_hash`, `related_ref`, `state` or source-owned identity
fields. Do not return an already active document: every explicit issuance is a
new fiscal version and the framework rejects rows already present in the active
history.

The remote operation must still be retry-safe. If the provider has an
idempotency mechanism, use it. If a response is ambiguous, verify the remote
document or raise an error that tells the operator to reconcile the provider
account before retrying. A retry must not silently mint duplicate final
documents.

Sales has the same issuance-intent boundary described in the base guide: every
explicit call is meant to produce a new version, even when the payload is
unchanged. A key derived only from order and payload can replay a rollback but
collapses deliberate identical versions; a random per-transaction key cannot
correlate a retry after that transaction rolls back. The hook currently
receives no operation-correlation token, so use the strongest provider-side
mechanism available and make unresolved ambiguity explicit rather than hiding
it.

#### PDF retrieval

`_get_sale_fiscal_document_pdf` receives the exact registry row being printed
or retried. Validate that it is an active document of the expected provider,
type family, company and order before using its remote identifier.

Return bytes beginning with `%PDF-` or `None`. When the provider is still
rendering, signal it with `L10nPtPdfPendingError` and use the base
`_l10n_pt_retry_pdf_operation` primitive instead of writing a local retry
loop. After the shared budget, best-effort issuance normally returns `None` so
print flows can use the uncertified fallback. Reserve other `UserError` cases
for permanent states the user can act on during an explicit retry; print
orchestration may contain errors rather than block the business document.

Do not create the attachment. `l10n_pt.fiscal.document` validates and stores
the bytes and links `pdf_attachment_id`.

#### Cancellation

`_void_sale_fiscal_document` only performs and confirms the remote cancellation.
It must not write the registry row state.

After the hook succeeds, the sales cancellation wizard writes:

- `state = "cancel"`;
- `pdf_attachment_id = False`;
- `preview_url = False`;
- the sales cancellation reason, user and date.

Treat an already-cancelled remote document as success only after reading or
otherwise confirming that state. Otherwise raise so the local row remains
active and the user can retry.

Sales documents are versioned commercial documents. Cancellation is not followed
by downloading a cancelled print version. A corrected or updated order issues
a new version instead.

### Reference implementation

`l10n_pt_sale_invoicexpress/models/fiscal_provider.py` is the reference
implementation. It demonstrates:

- OR/PF endpoint mapping and NE remapping;
- canonical payload construction;
- pre-final validation of the provider draft total;
- verified client resolution;
- registry-value construction without direct registry writes;
- account validation before operating on historical rows;
- idempotent cancellation confirmation;
- pending PDF handling.

### Adapter checklist

A sales provider adapter is ready when it:

- [ ] declares the supported commercial types accurately;
- [ ] preserves the cooperative `super()` fallback for other source models;
- [ ] returns a deterministic canonical payload, or documents why it cannot;
- [ ] creates and finalizes remote documents with retry-safe semantics;
- [ ] returns only registry values and never registers rows directly;
- [ ] supplies `provider` and `provider_account` for every issued document;
- [ ] returns PDF bytes without creating attachments;
- [ ] cancels exact registry rows idempotently;
- [ ] tests issue, reissue, payload-change detection, print, PDF retry and
      cancellation flows.
