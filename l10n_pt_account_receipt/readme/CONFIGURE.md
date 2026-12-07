No configuration is needed in this module itself. A certified
invoicing provider must be installed and implement the receipt methods
for the module to issue anything — without one, invoices simply never
become receipt-eligible.

Receipts are enabled per sales journal through the **Payment
Receipts** flag on the journal form (Invoicing > Configuration >
Journals). It defaults to on and only takes effect on sales journals
of Portuguese companies — existing journals need no migration; uncheck
it to disable receipts for a journal.
