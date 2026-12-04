# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

{
    "name": "Portugal - FaturaCerto Invoicing",
    "summary": "Portuguese certified invoices issued through FaturaCerto",
    "version": "20.0.1.0.0",
    "license": "AGPL-3",
    "author": "Open Source Integrators, Daniel Reis, Odoo Community Association (OCA)",
    "category": "Accounting/Localizations/EDI",
    "website": "https://github.com/OCA/l10n-portugal",
    "depends": ["l10n_pt_invoice_provider", "l10n_pt"],
    "data": [
        "views/res_company_view.xml",
        "views/account_journal_view.xml",
        "views/account_tax_view.xml",
        "views/account_move_view.xml",
    ],
    "post_init_hook": "post_init_hook",
    "maintainers": ["dreispt"],
    "development_status": "Alpha",
    "installable": True,
}
