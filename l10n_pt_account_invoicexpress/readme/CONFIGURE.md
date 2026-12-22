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
  including AT registration where applicable. Odoo does not configure
  or send a series — it uses the account's defaults.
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
   **Portugal Certified Invoicing**. Under **InvoiceXpress API**, pick
   the **Provider** record serving this company — use **Create and
   edit** for a new one — then fill in **Account Name** and **API
   Key**, and save. The credentials live on the provider record and
   can also be edited in its form.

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

## Choose when legal documents are issued

In the same Settings section, under **Document Issuance**, select the
**InvoiceXpress Provider** record serving this company — use **Create and
edit** for a new company and fill in the account credentials in the
provider form. Once linked, four dropdowns control how eagerly each
document family is issued and its PDF fetched:

- **Invoices PDF**: invoices are always issued at posting; this only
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
2. Select **InvoiceXpress** in **Legal Document Provider**, then fill in
   **InvoiceXpress Doc Type** (Invoice, Invoice Receipt or Simplified
   Invoice). The journal reuses the company's InvoiceXpress credentials
   configured in Settings.

## Before going live

- Test posting from a disposable Odoo database connected to an
  InvoiceXpress sandbox, not a production account.
- Verify the remote document number and that **Print** shows the
  certified InvoiceXpress PDF.
- Send invoices with the standard Odoo **Send & Print** action; it uses
  the stored certified PDF.
