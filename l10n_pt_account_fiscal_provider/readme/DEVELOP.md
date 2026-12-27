## Fiscal provider developer guide

This guide is for developers implementing a legal document provider adapter,
such as InvoiceXpress. It describes the current framework contract and the
responsibilities of each side.

This is the developer documentation fragment for the module. The generated
`README.rst` and `static/description/index.html` are derived artifacts; edit
this fragment, not those files.

### First invoice adapter

Start with one document type, such as `FT`. Add receipts, transport,
commercial documents, custom series, and PDFs only as needed.

1. [Declare the adapter](#creating-an-adapter-addon), then implement
   `_is_available` and `_get_document_type` as local checks.
2. Implement `_check_document_before_issue` for provider validation.
   It may read remote state if necessary but must not change it.
3. Implement `_create_fiscal_document` to create or recover the same
   final document on retries. Do not add a posting hook.
4. After the provider confirms issuance, store the source pointer and
   record the issued document:

   ```python
   invoice._l10n_pt_store_document(remote_id, number)
   invoice._l10n_pt_record_issued_invoice(
       self.code, doc_type, remote_id, number, preview_url=preview_url
   )
   ```

   Here, `doc_type` is the exact AT type, not the provider endpoint name.
   Recording a document saves the local audit row; it does not issue the
   document or register a series with AT.

For the complete flow, see [Issuance rules](#issuance-rules). Before shipping,
use the [implementation checklist](#implementation-checklist).

### Scope and architecture

`l10n_pt_account_fiscal_provider` owns the base contract. Two optional bridge
modules extend it:

- `l10n_pt_sale_fiscal_provider` for commercial sales documents. See
  [its developer supplement](https://github.com/OCA/l10n-portugal/blob/20.0/l10n_pt_sale_fiscal_provider/readme/DEVELOP.md).
- `l10n_pt_stock_fiscal_provider` for transport documents. See
  [its developer supplement](https://github.com/OCA/l10n-portugal/blob/20.0/l10n_pt_stock_fiscal_provider/readme/DEVELOP.md).

The moving parts are:

```text
Odoo source document
  account.move, account.payment, sale.order or stock.picking
        |
        | bridge module: lifecycle trigger, policy, access checks,
        | PDF caching and fiscal-registry orchestration
        v
l10n_pt.fiscal.provider hook
        |
        | adapter: provider API transport, payload mapping,
        | remote lifecycle and provider-specific validation
        v
Provider service
        |
        v
l10n_pt.fiscal.document audit row + source document identity + PDF attachment
```

The framework is not an invoicing service client. It owns the Odoo-side
lifecycle. The adapter owns the conversation with the provider service.

Supporting a new kind of Odoo source document is framework bridge work, not
adapter work. A provider adapter should implement hooks for the source models
already bridged by the framework. It should not add its own posting triggers or
a parallel fiscal-document lifecycle on those models.

### Responsibility split

| Concern | Framework | Adapter |
| --- | --- | --- |
| Lifecycle triggers | Owns posting, reconciliation, validation, print and cancel entry points. | Does not trigger a second issuance from its own posting hooks. |
| Provider resolution | Resolves the configured or issuing provider and rejects missing adapters. | Overrides `_get_provider` when rows are account instances. |
| Document type storage | Stores the AT document type on mixin-backed source snapshots. | Maps each source document to the AT type it supports. |
| Local validation | Performs structural checks common to the flow. | Validates provider-specific constraints and payload content. |
| Remote issuance | Calls the issuance hook at the right moment. | Creates, finalizes and confirms the remote document. |
| Source identity | Provides `_l10n_pt_store_document` as the only sanctioned write path for `l10n_pt_doc_id` and `l10n_pt_doc_number`. | Calls it after remote issuance is confirmed. |
| Fiscal registry | Validates, fills and registers the adapter's issuance result through `l10n_pt.fiscal.document.create_fiscal_doc`. | Adapters report remote identity, number, type and optional metadata; they do not build registry rows or handle storage failures. |
| PDF storage | Fetches through the adapter, validates PDF bytes, stores attachments, pins previews and invalidates pre-cancellation copies after cancellation. | Returns PDF bytes. It does not create attachments itself. |
| Cancellation orchestration | Blocks local cancellation until the provider hook succeeds, records local audit data and mirrors registry state through the documented methods. | Performs the remote cancellation idempotently and reports success or failure. |
| Document series | Owns the local series mirror, picker and local resolution helper. | Mirrors the remote catalog and transmits the resolved provider-native series identifier. |
| Provider API | No provider-specific knowledge. | Authentication, endpoints, payload mapping, remote errors, idempotency and rate limits. |

### Creating an adapter addon

Add the bridge modules for the document families you support. For an
accounting provider the minimum dependency is:

```python
"depends": ["l10n_pt_account_fiscal_provider"]
```

Extend `l10n_pt.fiscal.provider` with `_inherit` and no `_name`. Declare the
adapter code on the `code` selection. This is the same cooperative dispatch
pattern used by `payment.provider` and `delivery.carrier`:

```python
from odoo import api, fields, models


def _archive_my_providers(records):
    records.sudo().write({"active": False})


class L10nPtFiscalProviderMine(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    code = fields.Selection(
        selection_add=[("my_code", "My Provider")],
        ondelete={"my_code": _archive_my_providers},
    )
```

The `ondelete` policy archives provider rows when the adapter is uninstalled.
Rows must not disappear: issued documents and cached PDFs still reference the
provider historically.

#### Provider rows and account cardinality

A provider row is the runtime registry record the framework resolves. The
cardinality is adapter-specific: one row can represent the whole integration,
or each row can represent one integration account instance.

- A singleton provider can register one row from its `post_init_hook`:

  ```python
  def post_init_hook(env):
      env["l10n_pt.fiscal.provider"]._register_provider("my_code")
  ```

  Declare the hook in the manifest as `"post_init_hook": "post_init_hook"`.

- A per-company account provider, such as InvoiceXpress, can have several rows
  with the same code. It overrides `_get_provider(code, company=None)` to
  resolve the row linked to the company and exposes row creation or selection
  in its configuration UI. Rows created through a settings many2one need a
  `default_code` context because `code` is required and readonly.

Do not assume the base `_get_provider` singleton fallback is enough for a
multi-account provider. Runtime resolution, credential checks and issuance must
all resolve the same account row. A company-linked implementation looks like:

```python
@api.model
def _get_provider(self, code, company=None):
    if code != "my_code":
        return super()._get_provider(code, company=company)
    company = company or self.env.company
    return company.sudo().myprovider_provider_id
```

Account credentials and behavior options belong on the provider row, not on
`res.company`. The company should only link to the account serving it.

#### Cooperative overrides

Every contract override starts with the code guard and delegates other codes:

```python
def _is_available(self, config_record):
    if self.code != "my_code":
        return super()._is_available(config_record)
    self.ensure_one()
    ...
```

A provider can be implemented by several family addons. For example,
InvoiceXpress has account, sale and stock adapter modules sharing the
`invoicexpress` code. When a method receives a source model your addon does
not handle, delegate to `super()` instead of returning a hard failure. The
next family adapter or the base default can then handle it.

```python
def _get_document_type(self, document):
    if self.code != "my_code":
        return super()._get_document_type(document)
    if document._name != "account.move":
        return super()._get_document_type(document)
    ...
```

### Core provider contract

These hooks live on `l10n_pt.fiscal.provider`.

| Hook | Default | Contract |
| --- | --- | --- |
| `_is_available(config_record)` | `False` | Cheap local availability check. Despite the historical argument name `journal`, the record is polymorphic: a journal for accounting documents, an order for sales documents, or an operation type for transport documents. Do not call the provider API here. |
| `_get_document_type(document)` | `False` | Return the AT document type code for the source document, or `False` when unsupported. Use AT codes such as FT, NC, RG or GT, not provider endpoint vocabulary. Must be cheap and API-free because computes call it. |
| `_auto_create_payment_receipts(journal)` | `True` | Whether posting or reconciliation may automatically issue receipts for this fiscal journal. Explicit issuance remains available either way. |
| `_check_document_before_issue(document)` | No-op | Validate a draft or otherwise not-yet-issued document before the business operation crosses the point of no return. Raise `UserError` for user-correctable problems. Do not mutate local or remote state. |
| `_create_fiscal_document(document)` | Raises | Required for sources using the core lifecycle, currently accounting and stock. Create and finalize the legal document remotely, store its identity and register it. Must be idempotent across transaction retries within the multi-document limits described below. Sales uses its own narrower issuance hook. |
| `_cancel_fiscal_document(document)` | Template | Source-level cancellation. Iterates the source's `done` registry rows and dispatches each to `_cancel_fiscal_document_row`; falls back to `_annul_unregistered_document` when no rows exist. Do not override. |
| `_cancel_fiscal_document_row(fiscal_document)` | Raises | Cancel one registry row's remote document, idempotently, then mirror it with `fiscal_document._record_cancellation()`. The single remote-void hook adapters implement. |
| `_annul_unregistered_document(document)` | Raises | Optional fallback voiding a remote document whose registry rows are missing. Needed when issuance registration can fail after the remote document exists. |
| `_get_fiscal_document_pdf(document, remote_id=None)` | `None` | Return the provider PDF bytes for the issued document, or `None` when unavailable. `remote_id` identifies one document when the source carries several. |
| `_get_draft_document_pdf(document)` | `None` | Optional provider-rendered draft preview. Return bytes or `None`. A pending render raises `L10nPtPdfPendingError` so the user retries instead of receiving a wrong render. |
| `_fetch_pdf_on_cancel(document)` | `True` | Whether the framework should try to download the regenerated cancelled PDF immediately after cancellation. Return `False` when the provider renders it asynchronously and the immediate attempt cannot succeed. |
| `_supports_document_series(document)` | `False` | Cheap local check telling whether this document can be issued on a user-selected series. Do not call the provider API. |
| `_requires_document_series(document)` | Same as support | Return false when an empty selection uses the provider default. |
| `_sync_document_series()` | `0` | Mirror the provider's complete series catalog for the current company into `l10n_pt.fiscal.series` as one snapshot and return the number of eligible rows. |

#### Accounting source specifics

Customer invoices and credit notes use `account.move`:

- `account.move._post` pre-flights due provider documents before posting and
  calls `_create_fiscal_document` only for records actually posted.
- Adapters validate corrective-document origins in their pre-issue checks.
- Draft provider previews are optional through `_get_draft_document_pdf`.
  They must not create fiscal registry rows because nothing was issued.

Payment receipts use `account.payment`:

- The framework calls issuance when an enabled payment posts, when a matching
  reconciliation is created, and through the explicit receipt action. At plain
  posting time reconciliation may not exist yet; the adapter must tolerate
  having nothing to issue and return without creating a document.
- `payment._l10n_pt_receipt_lines()` returns the `{invoice: amount}` mapping
  eligible for receipt issuance. One payment can therefore produce several
  receipts. Register every receipt and store the source pointer with
  `additional=True` after the first one.
- `payment._l10n_pt_fiscal_journal()` resolves the journal carrying the fiscal
  configuration. A payment settling an invoice follows the invoice journal;
  a standalone payment falls back to its own bank journal.
- `_auto_create_payment_receipts(journal)` only controls automatic issuance.
  Explicit user issuance remains available.

#### Issuance rules

`_create_fiscal_document` is the hardest part of the contract. Follow these
rules:

1. Work on exactly one source document. Call `document.ensure_one()`.
2. Check write access on the source document.
3. Reject a document assigned to another provider.
4. Call issuance through `l10n_pt_create_document`, which runs
   `_check_document_before_issue` before invoking the issuance hook. A
   business flow may also preflight earlier, before local posting or
   validation. Do not repeat the hook inside `_create_fiscal_document`
   merely to cover explicit issuance.
5. If the source already has the intended document identity, return without
   creating another remote document, unless the source contract explicitly
   supports deliberate additional documents.
6. Build the full payload before the first remote mutation when the provider
   API allows it.
7. Use an idempotency mechanism supported by the provider. A posting batch is
   one database transaction. A failure on a later document rolls back earlier
   local writes while their remote documents may already exist. Retrying must
   replay or adopt the same remote document, never mint duplicates. For the
   retry-vs-deliberate-document distinction, the framework stamps
   `l10n_pt_issuance_ordinal` in context — the count of the source's registry
   rows plus one, which rolls back with the transaction. Read it through
   `self._l10n_pt_issuance_ordinal()` (1 when absent) and scope the
   idempotency key to it; InvoiceXpress guides use
   `ODOO-<source id>-<ordinal>` for this.
8. Treat the remote document as fiscal truth only when the provider confirms
   the final state and returns a stable remote identifier and number.
9. Store identity through:

   ```python
   document._l10n_pt_store_document(remote_id, number)
   ```

   Pass provider-specific extra fields through the `extra` dictionary when
   needed. Never write `l10n_pt_doc_id` or `l10n_pt_doc_number` directly. For
   a source that intentionally carries several documents, pass
   `additional=True` so the pointer moves to the newest document instead of
   rejecting the relink.
10. Record every issued remote document through the per-flow helper in the
    [fiscal registry recording table](#fiscal-document-registry). The registry
    keeps the complete history even when the source pointer only remembers the
    newest document.

For multiple documents on one source, key the provider operation to the
issuance ordinal as well as the source. The core entry point stamps it for
account and stock, so a rolled-back retry can replay the same operation,
while a later additional document gets a new ordinal. The sales hook has a
separate lifecycle; see the sales supplement.

The base `_account_move_doc_types` dictionary is a convenience for the common
`out_invoice` to FT and `out_refund` to NC mapping. Providers may support only
a subset or override the mapping entirely.

#### Cancellation rules

Cancellation is remote-first:

1. The adapter performs the remote cancellation.
2. Only after remote success does it mirror the local registry row.
3. A provider or network failure raises and blocks the local business cancel.
4. An already-cancelled remote document counts as success when the adapter can
   confirm that state. This makes batch retries safe.

The cancellation reason travels in context as `l10n_pt_doc_cancel_reason`.
Providers requiring a reason can use the `_l10n_pt_cancel_reason()` helper,
which applies the generic fallback when no wizard reason exists.

Adapters implement cancellation at the registry-row level:

- `_cancel_fiscal_document_row(fiscal_document)` voids only that row's remote
  document — idempotently — and then calls `fiscal_document._record_cancellation()`.
- `_annul_unregistered_document(document)` covers the gap where the source's
  remote document exists but its registry rows were lost or never written.
  The default refuses, so a provider that supports no cancellation at all
  blocks the local cancel instead of orphaning remote documents.

The base `_cancel_fiscal_document(document)` is the source-level template and
should not be overridden: it iterates the source's own `done` registry rows in
order, dispatches each to `_cancel_fiscal_document_row`, and falls back to
`_annul_unregistered_document` when no rows exist. Because every `done` row is
iterated, a cancelled source never keeps a live remote document behind.

The registry's private `l10n_pt.fiscal.document._record_cancellation()` never
calls the provider. It records a confirmed cancellation and invalidates the
current PDF and preview URL. The account provider addon supplies the button
and `action_cancel_document()`, which dispatches to the provider hook.

#### PDF rules

The adapter's PDF hook has a narrow job: return bytes beginning with `%PDF-`,
return `None` when no PDF exists, raise `L10nPtPdfPendingError` when the
provider is still rendering the PDF, or raise another `UserError` for a
permanent user-actionable provider state. Import the pending signal from
`odoo.addons.l10n_pt_account_fiscal_provider.exceptions`.

Use `self._l10n_pt_retry_pdf_operation(operation, raise_pending=...)` when a
flow needs the shared asynchronous-render budget. It retries only the
standard pending signal, for four total attempts with a two-second default
delay. Permanent errors are not retried. `raise_pending=True` propagates the
final pending signal; `False` converts it to `None` for best-effort issuance
flows. Do not write another retry loop or duplicate the timing constants.

The framework owns the rest:

- validates the PDF signature;
- creates and names attachments through the registry-owned
  `l10n_pt.fiscal.document._create_pdf_attachment` primitive;
- stores field-backed invoice PDFs where appropriate;
- links the fiscal registry row to the same attachment rather than duplicating
  the bytes;
- pins the form preview;
- applies the bounded pending-render policy where the flow requires it;
- serves the stored PDF on print and download;
- prevents pre-cancellation PDFs from being served as current documents. Account
  and stock cancellation detaches and renames them while keeping them as audit
  attachments; sales cancellation clears the current registry links and keeps the
  original attachment as history.

Do not create `ir.attachment` records in adapter PDF hooks. Do not overwrite a
previously issued PDF. A provider-regenerated cancelled copy is a new versioned
artifact.

When the provider returns a signed URL, pass it to
`self._l10n_pt_download_pdf_url(pdf_url)` instead of calling `requests.get`
directly. Override `_l10n_pt_is_trusted_pdf_host(hostname)` to opt in to the
provider's download endpoints; the default is false. Prefer endpoint families
over hard-coded bucket names so provider storage migrations do not break the
integration.

The download primitive enforces the shared safety rules: plain HTTPS, no
user-info, no unusual port, no `api_key` query parameter, a trusted host, no
redirects, no forwarded API credentials, a 15-second timeout, an HTTP 200
response and bytes beginning with `%PDF-`. Invalid or unavailable downloads
return `None`; the calling flow decides whether that means pending, a clean
user error or a missing optional PDF.

#### Document series

The local series model is `l10n_pt.fiscal.series`. Important fields are:

- `provider_id` and `company_id` scope the mirror row;
- `remote_code` is the stable mirror key; it is not necessarily the payload
  value transmitted at issuance;
- `code` and `name` are user-facing;
- `doc_type` is the AT document type metadata mirrored from the provider;
- `active` is local availability: remote registration plus manual archive.

Series eligibility is document-type specific. An invoice series must not be
treated as interchangeable with a receipt or transport series. When the
provider catalog does not expose a type, mirror the series and its available
metadata honestly; do not treat it as a universal series at issuance time.
The framework treats an untyped mirror as eligible only where the provider
supports untyped series.

Read the selection with `document._l10n_pt_doc_series_for(doc_type)`.
For ordinary pins, a document pick can override the configuration
pin. A provider-specific collection may be authoritative instead:
InvoiceXpress resolves the exact type in that collection and checks
live eligibility. The adapter owns what goes on the wire, which may
not be `remote_code`.

Use `_supports_document_series` to enable the picker. Override
`_requires_document_series` to return false when an empty selection
uses the provider account default. Neither hook calls the provider API.

After fetching a complete catalog, normalize eligible rows into a
mapping of remote code to mirror values (`name`, `code`, `doc_type`,
optional `family_id` and `metadata`). Apply it with:

```python
return self.env["l10n_pt.fiscal.series"]._apply_series_snapshot(
    self, company, snapshot
)
```

Never pass a failed or partial fetch as a complete snapshot. Missing
rows are archived, not deleted. Returning rows are reactivated only
if sync archived them; manual archives stay inactive.

### Fiscal document registry

`l10n_pt.fiscal.document` is the audit trail of provider-issued legal
documents. `create_fiscal_doc(vals, source=...)` checks and stores the caller's
prepared values. Pass `document_kind` in `vals` for all flows. Pass
`backfill=True` for migrations and historical imports, where `source` and the
legal number may be omitted. Storage errors propagate. The API
is idempotent on provider, provider account, company, document type and
remote identifier — a replay returns the existing row.

| Flow | After the provider confirms issuance |
| --- | --- |
| Invoice | Store the source pointer, then call `invoice._l10n_pt_record_issued_invoice(...)`. |
| Receipt | Store the source pointer, then call `payment._l10n_pt_record_issued_receipt(...)` with the amount of that receipt, not the whole payment. |
| Transport | Store the source pointer with `additional=True`, then call `picking._l10n_pt_record_issued_transport(...)`. |
| Sales | Return the remote result; the sales bridge registers it. |

For flows calling `create_fiscal_doc` for fresh issuance, the adapter
result carries these values:

| Field | Meaning |
| --- | --- |
| `provider`, `provider_account` | Provider code and external account name from the configuration used for the remote call. |
| `doc_type` | AT document type code chosen by the adapter. |
| `doc_remote_id` | Stable provider document identifier, stored as a string even when the provider uses numeric IDs. |
| `name` | Human-readable legal document number. |
| `date` | Issue date. |
| `currency_id`, `amount_total` | Document currency and total when meaningful. |
| `preview_url` | Ordinary HTTP(S) provider backoffice link. Never include credentials. |
| `external_reference` | External reference or idempotency key used at issuance. |
| `atcud` | ATCUD when the provider returns it. |
| `environment` | Provider environment, such as sandbox or production. |

The issuing flow prepares the remaining values:

- `document_kind` is fixed by the calling flow, never taken from the result;
- `company_id` comes from the source company, and `currency_id` from the
  source's currency or the source company's; the issuance workflow rejects
  a contradictory company before registration;
- `doc_remote_id` and `name` (the legal document number) are required: a result
  without them is an adapter contract violation, not a partial success;
- when the `doc_type` has a known AT document class it must match the flow's
  kind — an invoice type on a transport issuance is rejected;
- Fresh issuance starts in `done` with no PDF attached. The issuing flow
  sets those values explicitly; the registry derives the source model and ID
  only from `source`;
- a replayed row that is already cancelled, linked to another source or of a
  different kind is rejected; an unlinked replayed row is linked to the
  source;
- validation errors always raise — they report adapter contract violations
  or provider misbehavior;
- local registry storage failures propagate to the caller.

Pass `source=document` and let the registry store the link. The owning bridge
extends `_source_models` so the registry can open records of that model.

Do not duplicate registry validation in an adapter.

### Mixin helpers adapters should use

Source models using `l10n_pt.fiscal.provider.mixin` expose helpers that carry
framework invariants:

- `_l10n_pt_store_document(remote_id, number, extra=None, additional=False)`:
  the only sanctioned identity write path.
- `_l10n_pt_store_cancel_audit()`: records the user, date and cancellation
  reason after the provider confirms the cancellation.
- `_l10n_pt_doc_series_for(doc_type)`: resolves the applicable local series.
- `_l10n_pt_registry_provider(remote_id=None)`: resolves the provider that
  actually issued a document from registry history.

The framework, not the adapter, normally calls the PDF polling, caching,
attachment and cancelled-copy refresh helpers. Adapters should not duplicate
that orchestration.

### Security and reliability requirements

- Convert provider API failures into `UserError` with actionable text. Do not
  expose raw stack traces to users.
- Never log secrets. Provider request URLs can contain API keys in query
  strings; log paths and payload summaries rather than full URLs when needed.
- Keep provider hooks callable safely under normal user permissions. Check the
  source record access needed by the operation. Use `sudo()` only for narrow
  framework-owned writes that the user is already entitled to trigger.
- Treat registry rows as audit data. Do not update an existing row with a new
  payload or number when an idempotent replay finds it.
- Make remote state transitions idempotent. If a response is ambiguous, verify
  the remote state before declaring success.
- Validate all external URLs before using them as preview links or PDF sources.
- Do not make availability, document type or series-support computes call remote
  APIs. They run on form loads and list rendering.
- Keep provider-specific validations in the adapter. Do not weaken common
  Portuguese structural checks provided by the framework.

### Testing expectations

Adapter tests should exercise user-facing flows with a deterministic fake of
the provider HTTP API. Live provider calls do not belong in the regular test
suite.

At minimum cover:

1. successful issuance, number storage and registry registration;
2. a transaction retry or repeated call after a partially successful remote
   issuance, proving no duplicate is minted for single-document sources and
   documenting the correlation boundary for deliberate multi-document sources;
3. provider validation failures surfacing before posting or validation;
4. PDF pending, success and non-PDF responses;
5. source-level cancellation and registry-row cancellation, including retries;
6. multi-document sources when supported, such as several receipts or guides;
7. missing adapter or unlinked provider-account behavior;
8. series synchronization and series transmission when supported;
9. provider uninstallation behavior for cached documents;
10. access rights for the user role expected to run the flow.

InvoiceXpress is the reference implementation. Useful starting points are
`l10n_pt_account_invoicexpress/tests/invoicexpress_mock.py` and the family
adapter test suites.

### Shared workflow tests

Use the workflow helpers in the base addons' `tests/common.py` to exercise
an adapter through normal Odoo actions. Mix `AccountFiscalWorkflow`,
`SaleFiscalWorkflow`, or `StockFiscalWorkflow` into the corresponding
adapter test case. Add an explicit `test_*` method for each supported
workflow you want Odoo to run. Pass an actual configured provider record
and a real source fixture (a draft invoice or sales order, or a ready
picking). The helper performs the workflow and checks the fiscal registry.
Fake only the external service; do not mock the provider hooks themselves.
The InvoiceXpress test classes show how to wire each workflow. Keep API
payload and endpoint assertions in the adapter's own tests.

### Implementation checklist

A new adapter is ready when it:

- [ ] declares its provider code and uninstall `ondelete` archive policy;
- [ ] documents and implements its provider-row account cardinality;
- [ ] implements `_is_available` and `_get_document_type` without remote calls;
- [ ] implements provider preflight and uses the framework issuance entry
      point;
- [ ] issues final remote documents idempotently;
- [ ] stores mixin-backed source identity only through `_l10n_pt_store_document`;
- [ ] records every issued document using the helper for its source flow;
- [ ] implements idempotent remote cancellation when the provider supports it;
- [ ] returns provider PDFs as bytes and leaves attachment handling to the framework;
- [ ] implements series synchronization and transmission only where the
      provider supports them;
- [ ] tests issuance, cancellation, retry, PDF, multi-document and access paths;
- [ ] keeps provider-specific logic out of the framework modules.
