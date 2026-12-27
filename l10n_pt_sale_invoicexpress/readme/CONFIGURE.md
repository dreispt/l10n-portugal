1. Configure the InvoiceXpress account name and API key for the Portuguese
   fiscal company.
2. Select InvoiceXpress as the company's sales fiscal provider.
3. Make sure the VAT names on the order correspond to taxes with the same
   rates in InvoiceXpress. The estimate API selects taxes by name.

Estimates use the default InvoiceXpress sequence for their document type.
Sales cannot choose a sequence per document or synchronize fiscal series
with this addon.

Odoo records the issuing InvoiceXpress account on each new Sales fiscal
document. If you switch accounts, configure the original account before
cancelling one of its documents or requesting its PDF again. Odoo cannot
perform these operations on documents whose issuing account is unknown.

### On-demand sandbox test

Use the sandbox credentials documented by `l10n_pt_account_invoicexpress` and
select `--test-tags invoicexpress_live_sandbox/l10n_pt_sale_invoicexpress`.
The test issues a pro forma on the sandbox's default sequence, verifies its
PDF, then cancels it without canceling the Odoo order.
