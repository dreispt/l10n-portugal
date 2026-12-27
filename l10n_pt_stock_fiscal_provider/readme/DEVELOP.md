## Stock fiscal provider developer guide

This supplement describes the provider contract for legal transport documents
issued from `stock.picking`.

Read the
[base fiscal provider developer guide](https://github.com/OCA/l10n-portugal/blob/20.0/l10n_pt_account_fiscal_provider/readme/DEVELOP.md)
first. It covers provider registration, cooperative `self.code` dispatch,
security, idempotency, PDF rules and testing. This file only adds the stock
family details.

This is the developer documentation fragment for the module. The generated
`README.rst` and `static/description/index.html` are derived artifacts; edit
this fragment, not those files.

### Scope

The stock bridge covers transport document types such as:

- GT - transport document;
- GR - dispatch document;
- GD - return document.

The fiscal configuration record is the operation type, `stock.picking.type`.
It carries the provider, default document type and optional series pins. A
picking snapshots provider and document-type configuration when it is created
or refreshed. Users can override the type within the rules exposed by the
bridge.

One picking can carry several legal transport documents. The picking's
`l10n_pt_doc_id` and `l10n_pt_doc_number` point to the newest one; the fiscal
registry is the complete history.

A split provider implementation typically depends on the stock bridge and on
its account adapter, which owns the provider code declaration, credentials and
API plumbing:

```python
"depends": ["l10n_pt_stock_fiscal_provider", "l10n_pt_account_myprovider"]
```

A self-contained provider can instead declare everything in one addon. Keep the
same cooperative dispatch rules either way.

### What the stock framework owns

The bridge already owns:

- copying and refreshing operation-type fiscal defaults on pickings;
- provider installation and availability checks;
- the guide issuance policy: automatic, on print or manual;
- pre-flight before validation or explicit issuance;
- issuance triggers after validation, on explicit action or on print;
- all-or-nothing pre-flight ordering for batch validation;
- the manual additional-document action;
- print selection of the newest still-valid document;
- uncertified delivery-slip fallback;
- source-level cancellation of draft pickings and the explicit cancellation
  action for validated pickings;
- PDF byte validation, attachment storage, preview pinning and cancellation
  invalidation.

The adapter must not duplicate print orchestration or attachment handling.

### Which core hooks transport adapters implement

Transport providers use the core contract from the base guide. There is no
separate `_issue_stock_fiscal_document` hook today.

| Hook | Transport-specific expectations |
| --- | --- |
| `_is_available(config_record)` | Handle `stock.picking.type` as the configuration record. Check the company fiscal country, provider-account link and credentials. Delegate other record models to `super()` so the account adapter can handle journals. |
| `_get_document_type(document)` | For `stock.picking`, derive the intended AT transport type from the operation-type configuration or the picking snapshot according to the bridge semantics. Return `False` or delegate for unsupported types. Must not call remote APIs. |
| `_check_document_before_issue(document)` | Validate addresses, transport data, tax exemption data, document type support and provider payload constraints. The framework calls it before validation when applicable and from the core issuance entry point. |
| `_create_fiscal_document(document)` | Create and finalize one transport document for a validated picking. Store identity with `additional=True` and report the issuance result to the registry (`document_kind = "transport"`). Make reissued operations retry-safe within the limits described below. |
| `_annul_unregistered_document(document)` | Optional fallback voiding a remote guide whose registry rows are missing, resolved through the picking pointer. |
| `_cancel_fiscal_document_row(fiscal_document)` | Cancel one transport registry row without touching sibling rows: confirm the remote cancellation, then call `_record_cancellation()` on the row. Important because a picking can have several guides. |
| `_get_fiscal_document_pdf(document, remote_id=None)` | Return the PDF bytes for the requested remote document. The framework passes the registry row's `doc_remote_id` when printing an older valid document. |
| `_supports_document_series(document)` | Whether the provider can transmit a chosen series for this picking. Cheap and local. |
| `_sync_document_series()` | Mirror the provider's transport series catalog. |

#### Type derivation and issuance type

`_get_document_type(picking)` feeds the picking's stored type when the bridge
derives or refreshes defaults. It normally looks at the operation-type pin.
At issuance time the adapter must instead use the stored
`picking.l10n_pt_doc_type`, because that is the value the user saw and may have
overridden. Keep these two directions separate: deriving the snapshot from the
issuance implementation can become circular.

### Issuance rules specific to pickings

A transport issuance implementation should follow this sequence, entered
through `picking.l10n_pt_create_document()` so the framework runs provider
preflight and stamps the issuance ordinal. Do not rerun preflight inside the
hook merely because issuance was explicit:

1. Guard by provider code and delegate non-picking sources to `super()`.
2. Enforce one picking, write access, the expected provider and state `done`.
3. Resolve the stored `picking.l10n_pt_doc_type` and reject unsupported types.
   This respects manual overrides and additional-document use cases better
   than recomputing only the operation-type default.
4. Build the complete provider payload before mutating remotely.
5. Create and finalize the remote document using the provider's idempotency
   or lookup mechanism when one exists. If finalization is ambiguous, verify
   remote state before reporting success.
6. Extract the stable remote identifier and legal number.
7. Store the source pointer with:

   ```python
   picking._l10n_pt_store_document(
       remote_id,
       number,
       additional=True,
   )
   ```

   `additional=True` is required even for the first implementation of a
   multi-guide provider. It documents that later explicit issuance is a new
   document rather than an illegal relink.
8. Record the confirmed guide with:

   ```python
   picking._l10n_pt_record_issued_transport(
       self.code, doc_type, remote_id, number, preview_url=preview_url
   )
   ```

   The bridge supplies the picking, date and document kind. Each guide gets
   its own registry row.

Use `self._l10n_pt_issuance_ordinal()` in the provider operation key. A key
based only on the picking would collapse deliberate additional guides; a
random key would not survive a rollback. With a provider-side idempotency or
lookup mechanism, a retry reuses the same ordinal and a deliberate later guide
gets a new one. If remote state cannot be confirmed, report the ambiguity
rather than minting another guide.

### Cancellation semantics

A validated delivery cannot be cancelled as a stock operation. The bridge
therefore exposes a fiscal-only cancellation action: it calls the framework's
source-level cancellation template without changing the picking state.

The adapter implements the row-level hook only.
`_cancel_fiscal_document_row` voids one remote document and mirrors it with
`_record_cancellation()`; `_annul_unregistered_document` is the optional fallback
when the whole row set is absent. The framework iterates the picking's active
registry rows and never cancels the picking itself. Within that flow:

- active registry rows are the list of remote documents to cancel;
- each row transitions only after its remote cancellation is confirmed;
- an already-cancelled remote document counts as success only after
  confirmation;
- a failure on one row stops the operation before local mirroring of that row;
- row-level cancellation does not affect sibling rows;
- the pre-cancellation PDF remains only a detached audit attachment.

Do not serve a cancelled guide as the current print version. The stock print
path deliberately selects only rows still in state `done`. With no valid guide
left, printing falls back to the uncertified native delivery slip.

### PDF semantics

The newest still-valid registry row backs the certified print. The framework
passes that row's remote identifier to `_get_fiscal_document_pdf`. Implement
the hook so it honors the explicit `remote_id` argument instead of always using
`picking.l10n_pt_doc_id`; the picking pointer can reference a newer or already
cancelled document.

The adapter returns bytes. A still-rendering PDF is signaled with
`L10nPtPdfPendingError`; the bridge applies the shared bounded retry primitive
during issuance synchronization. The bridge stores the bytes as a plain
attachment, links `pdf_attachment_id` on the row and pins the picking preview.
Do not create or rewrite attachments in the adapter.

### Reference implementation

`l10n_pt_stock_invoicexpress/models/l10n_pt_fiscal_provider_invoicexpress.py`
is the reference implementation. It demonstrates:

- operation-type availability checks;
- automatic outgoing operation-type configuration;
- GT/GR/GD endpoint mapping;
- validation-time issuance;
- multi-document source identity with `additional=True`;
- transport registry registration;
- source-level and row-level cancellation;
- PDF retrieval by remote ID.

It also shows areas the base framework could absorb in the future, especially
cancellation orchestration. Those are evaluation items in the base guide, not
requirements to copy.

### Adapter checklist

A transport provider adapter is ready when it:

- [ ] handles `stock.picking.type` in `_is_available` and delegates other
      configuration records;
- [ ] derives and validates AT transport types without remote calls;
- [ ] validates addresses and transport payload data before issuance;
- [ ] issues final remote documents with the strongest retry correlation the
      provider API and current issuance-intent contract allow;
- [ ] stores the newest identity with `additional=True`;
- [ ] reports every issued guide's result to the registry as a transport
      fiscal document;
- [ ] implements source-level and row-level idempotent cancellation;
- [ ] honors `remote_id` in PDF retrieval;
- [ ] implements series synchronization and transmission when supported;
- [ ] tests validation, manual additional issuance, print, cancellation,
      row-level cancellation and multi-guide behavior.
