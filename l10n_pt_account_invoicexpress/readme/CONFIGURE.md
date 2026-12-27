## Set up InvoiceXpress

InvoiceXpress is a paid certified-invoicing service. Before connecting
Odoo, prepare the account using the official
[InvoiceXpress API setup tutorial](https://invoicexpress.com/faqs/api/utilizar/)
(Portuguese):

- In the InvoiceXpress account, verify the company name, address and
  Portuguese NIF match the Odoo company.
- Set up the invoice series following the official
  [series setup guide](https://invoicexpress.com/blog/series-de-faturacao-o-que-sao-e-como-comunicar/)
  and confirm the proper series and defaults for each document type,
  including AT registration where applicable. Series are created and
  registered in InvoiceXpress — Odoo does not manage them. Documents
  without a series selection use the account's defaults; see the
  series synchronization step below to enable per-document selection.
- Confirm the AT communication method with your accountant using the
  [AT communication guide](https://invoicexpress.com/faqs/at/comunicacao-documentos/).
- Generate an API key under **Conta > Integrações > API > Gerar
  chave** in the InvoiceXpress web app.
- Note the account name: it is the subdomain before
  `.app.invoicexpress.com` — do not copy the whole URL. Keep the API
  key private.

## Connect an Odoo company

1. Switch to the Portuguese company that issues the documents.
2. As an accounting administrator, open **Settings** and locate
   **Fiscal Documents in Portugal**. Under **InvoiceXpress
   Connection**, pick the **InvoiceXpress Account** record serving
   this company — use **Create and edit** for a new one — then open
   the provider record to enter **Account Name** and **API Key** and
   save. The credentials live on the provider record and can also be
   edited in its form.

Each Odoo company links to its own InvoiceXpress provider record:
InvoiceXpress accounts are per company, so never point two companies
at the same account. Do not change the account name on a provider
record that already issued invoices.

One company option is enabled by default in the same Settings section:

- **Sync Email and Phone** includes the customer's email and phone number
  in InvoiceXpress contact synchronization. Disable it when unclean local
  contact data makes InvoiceXpress reject customer creation or updates.

The option, like the credentials, is stored on the provider record,
so it follows the account rather than the Odoo company. Whether receipts
are issued automatically is controlled by the Receipts policy below,
not a separate toggle.

## Synchronize document series (optional)

Series selection is optional: documents without a pick issue on the
InvoiceXpress account default series. To choose series per document:

1. Confirm the series are created and AT-registered in InvoiceXpress.
2. In **Settings > Fiscal Documents in Portugal**, click **Sync
   Document Series** next to the series list link. To refresh just one
   account, use the same button on the provider record. Each
   AT-registered document category mirrors as a typed series row (e.g.
   `2026 (FT)`, `2026 (NC)`); categories without AT registration are
   not mirrored. The **Sync** button on the *Invoicing >
   Configuration > Portugal Document Series* list does the same for
   the providers configured on the current company's journals.
3. On each InvoiceXpress sales journal, pick the **Series**
   covering the InvoiceXpress série (e.g. `2026`) and set the
   **Invoice Document Type**. The series decides where documents are
   numbered; the type decides which invoice is issued. Journals that
   had per-type series pinned before families existed either migrate
   automatically when their pins agree or show a review warning until
   a series is selected.
4. Optionally override the series on individual invoices when the
   journal has no series. Picking an FT or FR series decides the
   document type: an FR series makes that invoice an
   invoice-receipt, even if the journal's default is a plain invoice.
   When a series is selected the typed sequence is resolved at
   issuance and the picker stays read-only.

Credit and debit notes correcting an issued invoice keep the series
recorded on the original, even if the journal's series changed
afterwards; standalone corrections use the journal's current series.
When a series is selected but the typed sequence it needs is missing
or inactive, issuance is blocked — Odoo never falls back to another
series or the provider default.

Run the sync again whenever series are added or re-registered in
InvoiceXpress. A series whose registration lapses is deactivated in
Odoo rather than deleted, and issuance with a stale series fails
loudly — it never silently falls back to the account default.

## Choose when legal documents are issued

After linking an account under **InvoiceXpress Connection**, find
invoice PDF and receipt options under **Certified Invoicing**, guide
issuance under **Certified Transport Docs**, and quotation issuance
under **Certified Sales Docs**. Guide and quotation options require
their respective addons. Four dropdowns are available:

- **Certified Invoice PDF**: invoices are always issued at posting; this only
  chooses when the certified PDF is fetched — **Automatic** (right after
  issuance) or **Manual** (on print demand).
- **Receipts**: **Automatic** (issue at posting or reconciliation),
  **On Print** (issue when the receipt is printed), or **Manual** (only
  through the *Issue Receipt* button; printing is blocked until issued).
- **Guides**: **Automatic** (issue at picking validation), **On Print**
  (issue when the delivery slip is printed), or **Manual** (explicit
  action only).
- **Quotations**: **Manual** (default — explicit action before printing
  or sending) or **On Print** (best-effort issuance when the quotation
  is printed or sent).

## Connect an Odoo sales journal

1. As an accounting administrator, open **Accounting > Configuration**.
   Under **Accounting**, select **Journals** and open the sales journal.
2. Select **InvoiceXpress** in **Legal Document Provider**, pick the
   **Series** for the InvoiceXpress série the journal numbers
   on (e.g. `2026` — series appear after **Sync Document Series**),
   then set **Invoice Document Type** (Invoice (FT), Invoice-Receipt
   (FR) or Simplified Invoice (FS)). Journals still carrying
   pre-family series pins show a review warning until a series is
   chosen. The journal reuses the company's InvoiceXpress credentials
   configured in Settings.

## Before going live

- On the InvoiceXpress provider record, select **Test** and enter the separate
  test account name and API key. Confirm with InvoiceXpress that the account
  is a sandbox. Test mode never uses Production credentials.
- Odoo neutralization switches InvoiceXpress providers to **Test**. If no
  test credentials are configured, the provider cannot make requests.
  Previously stored PDFs remain available.
- For databases neutralized before this feature was installed, select
  **Test** on the provider before running fiscal workflows.
- Test posting from a disposable Odoo database connected to an
  InvoiceXpress sandbox, not a production account.
- Verify the remote document number and that **Print** shows the
  certified InvoiceXpress PDF.
- Send invoices with the standard Odoo **Send & Print** action; it uses
  the stored certified PDF.

### Sandbox issuance test

In a disposable Odoo test database, supply these environment variables:

- `INVOICEXPRESS_SANDBOX_ACCOUNT_NAME` and `INVOICEXPRESS_SANDBOX_API_KEY`
  for a dedicated InvoiceXpress sandbox account.
- `INVOICEXPRESS_SANDBOX_COMPANY_VAT` for that account.
- Optionally, `INVOICEXPRESS_SANDBOX_SERIES` for a registered FT series in AT
  pre-production. Leave it unset to use the sandbox account's default series.

Run Odoo with `--test-tags invoicexpress_live_sandbox --stop-after-init` to
run the live tests for all installed InvoiceXpress adapters. To run only
Accounting, select `invoicexpress_live_sandbox/l10n_pt_account_invoicexpress`.
The Accounting case posts one sandbox invoice and verifies its PDF. It then
registers a payment, issues the receipt, and verifies the receipt PDF. Cleanup
cancels the payment and receipt before canceling the invoice.
Remote records are not rolled back. If issuance fails before
Odoo gets the remote ID, check the sandbox for `ODOO-SANDBOX-` references
before rerunning. The `invoicexpress_live` tag remains read-only.
