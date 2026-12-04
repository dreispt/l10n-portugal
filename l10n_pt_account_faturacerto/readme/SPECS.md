# FaturaCerto invoice provider

**Status:** in progress
**Date:** 2026-12-03
**Scope:** `l10n_pt_account_faturacerto` on Odoo 20
**Related:** `l10n_pt_invoice_provider`, `docs/L10N_PT_INVOICE_API.md`
(provider survey)

## Context

Portuguese companies can select FaturaCerto to issue and print certified
sales invoices through the same framework as InvoiceXpress and Vendus.
FaturaCerto exposes the richest surface of the surveyed providers: a
full REST API covering documents, clients, articles, series, receipts,
email delivery, PDFs and Peppol (CIUS-PT) export.

API reference: `https://faturacerto.pt/documentacao/api/openapi.yaml`
(base `https://faturacerto.pt/api/v1`, sandbox
`https://sandbox.faturacerto.pt/api/v1`, Bearer auth, amounts in integer
cents, `data.*` response envelope, `referencia_externa` idempotency).

## Spec

- Register `faturacerto` as an adapter (`_provider_code`).
  Administrators configure the API key,
  environment (sandbox/production) and optional white-label
  `empresa_id` on the company. Production is refused on neutralized
  databases.
- Document types: `out_invoice` → FT, `out_refund` → NC only. EUR
  currency, no cash rounding, no debit notes. Everything else is
  rejected in `_check_document_before_issue` before any network call.
- Emission (`POST /documentos`): `serie_id` resolved at issuance time —
  a series picked on the draft document wins, then the journal-pinned
  series code, otherwise the newest active, AT-communicated,
  non-recovery (`tipo_serie=N`, not `encerrada`) series of the type.
  The document picker is a Selection fed live from `GET /series` with
  the same eligibility filter, so only issuable series are offered;
  it applies to the document's own type only and never leaks into RG
  receipts. `data_emissao` from `invoice_date`,
  `data_vencimento` from `invoice_date_due`. `cliente_id` only for
  identified customers: partners with a usable tax ID are upserted via
  `POST /clientes` (by NIF); NIF-less partners issue as final consumer.
- Lines: each product line needs exactly one PT sale percent tax in
  the fiscal space (0/4/6/9/12/13/16/22/23 %), sent as `taxa_iva`
  string. `artigo_id` is mandatory — resolved per line through
  `POST /artigos/obter-ou-criar` keyed on a stable `referencia`
  (product internal reference or a description digest), cached per
  document. Unit price goes as integer cents (VAT-backed-out when the
  tax is price-included); line discounts go as
  `desconto_percentagem`. Zero-percent lines require
  `motivo_isencao` from a per-tax FaturaCerto exemption code (AT table
  M; M25 excluded as retired).
- Idempotency: `referencia_externa = ODOO-{tx}-{payload-fingerprint}`,
  well under the 100-char cap. Identical retries replay (HTTP 200);
  changed data gets a new reference. `confirmar_hora_sistema` is
  retried once on the documented 409.
- Remote result is verified before storing: `tipo_documento`, positive
  int `id`, non-empty `numero_completo`, `data_emissao` matching the
  invoice date, and `total_liquido_centimos`/`total_centimos` matching
  `amount_untaxed`/`amount_total` (absolute values — credit notes are
  negative in Odoo). Mismatches raise and never store a link.
- Credit notes: require `l10n_pt_faturacerto_credit_reason` (≤50 chars,
  `motivo`), a posted original `out_invoice` from the same company and
  customer issued through FaturaCerto. `documento_referenciado_id`
  points at the original document; each line carries
  `linha_referenciada_id` resolved by matching the Odoo credit line to
  exactly one original product line and checking it against
  `GET /documentos/{id}/linhas-retificaveis` (`quantidade_por_creditar`
  caps the credit). Remote line ids are stored on invoice lines
  (`l10n_pt_faturacerto_linha_id`) at FT issuance for this matching.
- PDF: `GET /documentos/{id}/pdf` is cached by the framework; a fetch
  failure keeps the issued document and can be retried on Print.
- Email: `can_email_document`/`email_document` map to
  `POST /documentos/{id}/enviar-email`; `data.enviado != true` raises
  with the provider `motivo`.
- Settlement: on `payment_state → paid`, `settle_document` reads the
  remote `estado_pagamento`; if `em_aberto`/`parcial` and the journal
  opted in (`l10n_pt_faturacerto_issue_receipts`), it emits an RG
  receipt (`POST /recibos`, `documento_id`, `metodo`, `data_pagamento`,
  idempotent `referencia_externa`) on the RG series. Best-effort:
  failures are logged, never block the payment.
- Cancellation: `cancel_document` reads the remote document first —
  an `estado` of `anulado` already counts as voided (idempotent
  retries) — then posts `POST /documentos/{id}/anular` with a `motivo`.
  The API refuses to annul paid or rectified documents (422), which
  propagates and blocks the local cancel.
- Pre-flight: `account.move._post` runs
  `_check_document_before_issue` for every due FaturaCerto document
  before posting, so misconfigured invoices fail while still drafts;
  `create_document` re-checks defensively. The issuance environment is
  stored on the move at issuance and write-protected afterwards, since
  PDF, settlement and cancel calls must reach the same FaturaCerto
  account.
- HTTP layer: Bearer token, `empresa_id` in body for partner tokens on
  write endpoints and in query for reads, no redirects, 5/30 s
  timeouts, structured error messages (401/403 auth, 422 with the
  API's `errors` detail, ambiguous POST outcomes warn that the document
  may exist remotely).
- Live tests are env-gated (`faturacerto_live` tag,
  `FATURACERTO_API_KEY` required; `FATURACERTO_ENVIRONMENT`,
  `FATURACERTO_SERIE_*`, `FATURACERTO_EMPRESA_ID` optional) and exercise
  the real sandbox.

## Out of scope (follow-ups)

- FS/FR simplified invoices, ND debit notes, OR/PF quotes, transport
  guides (GT/GR/GA) — the contract only exposes FT/NC today.
- Partial payments / multi-invoice receipts (`documentos` +
  `compensacoes` on `POST /recibos`): settlement only issues a full
  remaining-amount receipt.
- Withholding tax (`retencao_taxa`), price tables, recurring
  invoices, webhooks, CIUS-PT (Peppol) delivery, talão (receipt tape).
- Per-line `correcao_preco` credit notes (price corrections without
  returning units).

## Tasks

- [x] Scaffold addon, provider contract implementation, views
- [x] Mocked test suite + env-gated sandbox live test
- [ ] readme/ + generated README.rst
- [ ] Run test suite on Odoo 20, lint (pre-commit)
- [ ] Sandbox live run once `FATURACERTO_API_KEY` is available
