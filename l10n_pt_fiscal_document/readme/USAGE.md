# Usage

Open **Invoicing > Reporting > Fiscal Documents** to browse the
provider documents you can access. Filter by document kind (invoice,
receipt, transport, commercial), provider, state or date. Open a record
to check its issuing account, amount, source document and available PDF.
Providers and historical imports create the registry entries.

The smart button on an invoice or payment lists the fiscal documents
that reference it.

With the account provider addon installed, open the registry row and fill in
**Cancellation Reason** (sent to the provider; a generic reason is
used when left empty) and press **Cancel Fiscal Document**. Only that
remote document is voided on the provider — sibling documents issued from the same source stay
valid — and the row is marked cancelled with the reason kept for
audit. Providers that cannot void individual documents refuse with an
error instead of orphaning the remote document.

The Invoicing configuration menu lists fiscal providers, document series, and
series families. Provider synchronization and accounting policies are available
with the account provider addon.
