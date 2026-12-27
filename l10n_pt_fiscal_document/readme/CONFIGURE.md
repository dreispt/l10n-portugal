This module stores provider-reported fiscal documents and has no
configuration of its own. Provider bridges (such as
`l10n_pt_account_fiscal_provider`) register documents through it.

## Provider contract

The registry is provider-agnostic: it stores what providers report.
Issuance orchestration lives in the bridge modules — currently
`l10n_pt_account_fiscal_provider`, which depends on this module and
adds the provider contract plus the `account.move`/`account.payment`
orchestrators. Provider modules extend `l10n_pt.fiscal.provider`
itself (`_inherit`, `selection_add` on `code`, contract methods
guarded by `self.code`), resolved per source document via
`l10n_pt_doc_provider_id`.

Future bridges (`l10n_pt_stock_fiscal_provider`,
`l10n_pt_sale_fiscal_provider`) extend the same pattern: apply
`l10n_pt.fiscal.provider.mixin` to their source model, add a provider
pointer, and call the provider contract from their lifecycle
triggers. Each bridge also extends `_source_models` with
the additional source models it orchestrates.

### Registration vals

`create_fiscal_doc` is idempotent on
`(company_id, provider, provider_account, doc_type, doc_remote_id)`.
Supply `provider` and `provider_account` as strings.
A backfill replay returns the stored row unchanged. A fresh issuance
replay checks the existing row and can link it if it has no source yet.
Backfills pass `backfill=True` and provide:

- `provider` — the provider code;
- `provider_account` — the external issuing account name, or `-` when
  historical documents have no account evidence;
- `company_id`, `doc_type` — an AT document-type code from
  `_selection_l10n_pt_doc_type` (providers/localizations may extend
  the selection);
- `document_kind` — the normalized family (`invoice`, `receipt`,
  `transport`, `commercial`, `other`) so consumers filter without
  knowing the provider's `doc_type` vocabulary;
- `doc_remote_id` — the identifier assigned by the provider, distinct
  from the legal document number;
- `name` (document number), `atcud`, `date`, `amount_total`,
  `currency_id`, `environment` — mirrored from the provider
  response;
- `state` — the local lifecycle: `done` or `cancel`, mapped from the
  remote `estado` at registration time;
- `external_reference` — the idempotency key sent at issuance;
- `pdf_attachment_id` — link the PDF `ir.attachment` (reuse the one
  already cached on the source document, e.g. through
  `_l10n_pt_ensure_document_pdf()`; the registry stores no binaries);
- `preview_url` — external URL of the document on the provider side,
  used as fallback when no PDF was downloaded.

Pass the Odoo document as `source` to link it. The registry stores the
source model and ID, and can store an unlinked row when no source is
supplied. Issuance workflows
provide one source and a legal number; historical backfill may omit both.

### Registry obligations for providers

- **Register after issuance**: call
  `create_fiscal_doc(vals, source=...)` with `document_kind` in `vals` once the
  provider confirms the document exists remotely. `doc_remote_id` is
  required — a row means "this fiscal document exists remotely".
- **Mirror cancellation**: when the provider voids a document, flip the
  linked registry row to `cancel` via `_record_cancellation()` so the
  registry keeps mirroring remote state.
- **Stay strict**: raise `UserError` when issuance or voiding fails —
  the orchestrator relies on failure aborting the transition, never
  on partial local state.
