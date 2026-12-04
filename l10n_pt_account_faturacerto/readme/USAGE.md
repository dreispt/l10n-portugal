**Issuing invoices**

1. Create a customer invoice on a sales journal configured for
   FaturaCerto. Supported documents are EUR customer invoices
   (`out_invoice`) and credit notes (`out_refund`) whose lines have a
   single mainland Portuguese VAT rule each: a fiscal-space rate
   (23/22/16/13/12/9/6/4%) or a zero-percent sales tax with a
   **FaturaCerto VAT Exemption Code** configured on the tax form.
   Sections and notes are skipped; any other line type, missing tax,
   cash rounding, foreign currency or debit-note link is rejected
   before posting.
2. Pick the **FaturaCerto Series** on the draft when the journal
   default is not the right one — the dropdown lists the active,
   AT-communicated series fetched from FaturaCerto; leaving it on
   *Automatic* uses the journal's pinned series, or the newest active
   one. Confirm the invoice. Odoo upserts the
   customer when it has a valid tax ID, creates or fetches the catalog
   article for each line, then emits the document. The FaturaCerto ID,
   legal number (`numero_completo`) and environment are stored on the
   invoice and cannot be edited by hand — only the issuance flow
   writes them.
3. Use **View Document** or **Print** to get the official FaturaCerto
   PDF, which Odoo caches on the invoice. If the PDF cannot be fetched,
   the issued document is kept and printing can be retried later.
4. **Send & Print** uses Odoo's standard mail flow; to have
   FaturaCerto deliver the certified PDF by email instead, use the
   provider's send action, which calls `enviar-email`.

**Issuing credit notes**

1. Reverse a posted invoice that was issued through FaturaCerto (for
   example with the standard *Reverse* wizard). The wizard copies its
   reason into the **FaturaCerto Credit Reason** field; a reason of up
   to 50 characters is required and is sent as the NC `motivo`.
2. Each credit line must match exactly one product line of the
   original invoice (by product, or by description for lines without
   one). Before posting, Odoo reads the original document's
   `linhas-retificaveis` and rejects lines that would credit more
   than the remaining quantity or that point to a non-rectifiable
   remote line.
3. Confirm the credit note. Odoo emits an NC on the NC series with
   `documento_referenciado_id` set to the original document and each
   line carrying `linha_referenciada_id`. Partial credits are
   supported as long as the cumulative credited quantity stays within
   the original line.

**Receipts**

When **Issue FaturaCerto Receipts** is enabled on the journal, marking
an invoice as paid in Odoo (full payment) makes Odoo check the remote
document's payment status and, if still open, emit an RG receipt for
the remaining amount on the RG series with the configured payment
method. The sync is best-effort: failures are logged and the invoice
stays paid in Odoo; reconcile manually in FaturaCerto if needed.

**Cancelling documents**

Cancelling a posted invoice or credit note first annuls the FaturaCerto
document (`POST /documentos/{id}/anular`). If FaturaCerto refuses — for
example because the document is already paid or has been rectified —
the cancellation is blocked and the invoice stays posted; settle or
rectify it in FaturaCerto first. A document already annulled remotely
counts as done, so retrying a cancelled batch is safe.

**Retrying and reconciling**

Emission sends a `referencia_externa` derived from the database,
invoice and payload. Retrying an unchanged invoice replays the same
document (HTTP 200) instead of duplicating it; changing the invoice
data produces a new reference, so a previous remote document is never
silently adopted — reconcile it in FaturaCerto first. If FaturaCerto
cannot be reached during emission, check the provider before posting
again: the document may already exist remotely.
