# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Portugal - Fiscal Documents",
    "summary": "Registry of fiscal documents reported by providers",
    "version": "20.0.1.3.1",
    "license": "LGPL-3",
    "maintainers": ["dreispt"],
    "development_status": "Beta",
    "author": "Daniel Reis, Odoo Community Association (OCA)",
    "category": "Accounting/Localizations",
    "website": "https://github.com/OCA/l10n-portugal",
    "depends": ["account"],
    "data": [
        "security/ir.access.csv",
        "views/l10n_pt_fiscal_document_views.xml",
        "views/l10n_pt_fiscal_provider_views.xml",
        "views/l10n_pt_fiscal_series_family_views.xml",
        "views/l10n_pt_fiscal_series_views.xml",
    ],
    "installable": True,
}
