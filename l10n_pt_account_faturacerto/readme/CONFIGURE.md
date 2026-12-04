1. In FaturaCerto, create the company (or, for a white-label partner
   token, the sub-companies), the document series (FT, NC and, if
   receipts are used, RG), communicate them to the AT and wait until
   they are active. Series are annual: plan for a new series each year.
2. As an administrator, open the company form (**Settings > Companies**)
   and fill the *FaturaCerto* tab:
   - **FaturaCerto API Key** — the bearer token of the company, or of
     the white-label partner. Only visible to system administrators and
     never shown in logs or messages.
   - **FaturaCerto Environment** — *Sandbox* (default) points to
     `sandbox.faturacerto.pt`; *Production* points to
     `faturacerto.pt`. Production issuance is final: issued documents
     cannot be rolled back from Odoo.
   - **FaturaCerto Company ID** — only for white-label partner tokens:
     the FaturaCerto company this Odoo company maps to. Leave empty
     with a company token.
3. Go to **Accounting > Configuration > Journals**, open a Portuguese
   sales journal and select **FaturaCerto** as the *Legal Document
   Provider*. Optionally pin the series codes (**FaturaCerto FT/NC/RG
   Series**); when empty, the newest active, AT-communicated,
   non-recovery series of the type is resolved at issuance time.
4. To issue fiscal receipts when invoices are paid, enable **Issue
   FaturaCerto Receipts** on the journal and pick the **Receipt
   Method** (bank transfer, cash, Multibanco, card, MB WAY, cheque or
   payment gateway). An RG series must exist and be communicated.
5. The journal must belong to a Portuguese company (`PT` fiscal
   country) using EUR. Posting is blocked — before any network call —
   when the configuration is incomplete or the invoice is unsupported.
6. If you invoice exempt lines, open each zero-percent Portuguese sales
   tax (**Invoicing > Configuration > Taxes**) and pick the matching
   **FaturaCerto VAT Exemption Code** (AT table M) on its *FaturaCerto*
   group. The field only appears for Portuguese sale taxes at 0%.
