This feature depends on the InvoiceXpress Invoice generation feature.
See
<https://github.com/OCA/l10n-portugal/blob/20.0/l10n_pt_account_invoicexpress/README.rst>
for configuration details.

On Delivery Orders and Internal Transfer documents, validating the
transfer automatically generates an InvoiceXpress "Guia de Transporte"
for the Done quantities.

For VAT-exempt items, set the Tax Exemption Reason (PT) on the zero-rate
tax used by the sale line or delivery. InvoiceXpress accepts one reason per
transport document; deliver items with different reasons on separate guides.

### On-demand sandbox test

Use the sandbox credentials documented by `l10n_pt_account_invoicexpress` and
select `--test-tags invoicexpress_live_sandbox/l10n_pt_stock_invoicexpress`.
Confirm the sandbox's default transport series supports GT in AT
pre-production before running. The test validates a delivery, verifies the
guide's PDF, then cancels the guide without reversing the delivery.

When run after another InvoiceXpress sandbox case in the same test process,
Stock waits until 60 seconds have elapsed since that case finished. Running
Stock by itself does not wait.
