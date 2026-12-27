# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

{
    "name": "Portugal InvoiceXpress Integration",
    "summary": "Portuguese certified invoices using InvoiceXpress",
    "version": "20.0.1.3.0",
    "author": "Open Source Integrators, Odoo Community Association (OCA)",
    "license": "AGPL-3",
    "website": "https://github.com/OCA/l10n-portugal",
    "category": "Accounting/Localizations/EDI",
    "maintainers": ["dreispt"],
    "development_status": "Beta",
    "depends": [
        "l10n_pt_account_vat",
        "l10n_pt_account_fiscal_provider",
        "account_debit_note",
    ],
    "data": [
        "security/ir.access.csv",
        "wizard/l10n_pt_invoicexpress_recover_view.xml",
        "views/account_journal_view.xml",
        "views/account_tax_view.xml",
        "views/account_move_view.xml",
        "views/account_payment_view.xml",
        "views/l10n_pt_fiscal_document_views.xml",
        "views/l10n_pt_fiscal_provider_view.xml",
        "views/res_config_settings_view.xml",
        "views/res_country_view.xml",
        "views/res_partner_view.xml",
        "data/res.country.csv",
    ],
    "images": ["static/description/cover.png"],
    "application": True,
    "installable": True,
}
