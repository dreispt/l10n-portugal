On a posted customer invoice that was issued through a provider:

* **Print Receipt** (invoice form header) — issues the receipt when
  missing and downloads its PDF.
* **Void Receipt** (invoice form header) — annuls the active receipt
  through the provider; required before the invoice's payments can be
  unreconciled.
* **Issue Receipts** (mass action on invoices, also exposed as the
  *Issue Payment Receipts* server action) — sweeps the selected
  invoices and issues receipts for every eligible one.
* **Receipt** (smart button) — opens the invoice's receipt record.
* **Payment Receipts** (Invoicing menu) — lists every issued receipt.

A receipt is issued at most once per invoice. When the invoice leaves
the paid state — it is reverted to draft or cancelled — the active
receipt is annulled through the provider; paying it again and
re-issuing produces a new receipt.
