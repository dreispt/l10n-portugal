# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Portugal - Payment Receipts",
    "summary": "Issue and void payment receipts (RG) for paid invoices",
    "version": "20.0.1.0.0",
    "license": "LGPL-3",
    "maintainers": ["dreispt"],
    "development_status": "Alpha",
    "author": "Daniel Reis, Odoo Community Association (OCA)",
    "category": "Accounting/Localizations",
    "website": "https://github.com/OCA/l10n-portugal",
    "depends": ["account"],
    "data": [
        "security/ir.access.csv",
        "views/account_journal_view.xml",
        "views/account_move_views.xml",
        "views/l10n_pt_invoice_receipt_views.xml",
        "data/ir_sequence.xml",
        "data/ir_actions_server.xml",
    ],
    "installable": True,
}
