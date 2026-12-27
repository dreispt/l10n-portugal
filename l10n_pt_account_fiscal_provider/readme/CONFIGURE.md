1. Install the addon for the legal document provider you want to use.
   This framework does not include any providers by itself.
2. Configure the provider for the Portuguese company using the provider
   addon's instructions. Credentials and document defaults, where
   applicable, belong to that addon.
3. Go to **Accounting > Configuration > Journals** and open a sales
   journal for the Portuguese company. Select the provider in
   **Legal Document Provider** — only providers whose adapter addon is
   installed appear in the selector — complete any additional journal
   fields required by that provider, and save. Repeat for each sales
   journal that should use a provider.

Leave **Legal Document Provider** empty on journals that should not
send documents to an external service.

Payments take their provider from the sales journal of a linked invoice
when there is one. A standalone payment (no linked invoice) falls back
to its own journal, so a bank or cash journal also needs a provider
configured for its receipts to be issued.

Document generation eagerness is configured per provider. The everyday
surface is the provider's section in the invoicing settings — **Fiscal
Documents in Portugal** under **Invoicing > Configuration > Settings** —
where the company's provider record is picked or created under the
provider's connection setting (e.g. *InvoiceXpress Connection* for
InvoiceXpress) and each document family's policy is edited under its
subsection: *Certified Invoicing*, *Certified Transport Docs* or
*Certified Sales Docs* (*InvoiceXpress Document Options* for
InvoiceXpress). The same values can be edited directly on the provider
record in **Accounting > Reporting > Fiscal Providers** (debug mode),
which is also where adapters without a settings surface are configured.
Document series are mirrored per company: **Document Numbering** in the
same section refreshes them with **Sync Document Series**. Each document
family has its own policy:

- **Invoices PDF** (*Certified Invoicing*): issuance is always automatic
  and blocking at posting; the policy only chooses when the certified
  PDF is fetched — Automatic polls right after issuance, Manual fetches
  on print demand or through the explicit retry.
- **Receipts** (*Certified Invoicing*): Automatic issues at payment
  posting or reconciliation. On Print issues best-effort when the
  receipt is printed. Manual only issues through the payment's **Issue
  Receipt** button and blocks printing until then.
- **Guides** (*Certified Transport Docs*): Automatic issues at picking
  validation. On Print issues best-effort when the delivery slip is
  printed. Manual only issues through the explicit action and blocks
  printing validated deliveries until then.
- **Quotations** (*Certified Sales Docs*): Manual (default) requires
  explicit issuance before printing or sending. On Print issues
  best-effort at print or send time.
