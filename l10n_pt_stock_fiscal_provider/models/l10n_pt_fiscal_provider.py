# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class L10nPtFiscalProvider(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    # The guide document family is owned by the stock module; the account
    # families live in l10n_pt_account_fiscal_provider.
    guide_policy = fields.Selection(
        selection=[
            ("automatic", "Automatic"),
            ("on_print", "On Print"),
            ("manual", "Manual"),
        ],
        string="Guides",
        default="automatic",
        required=True,
        help="Automatic: issue at picking validation, blocking on failure, "
        "and poll the PDF. On Print: printing the delivery slip issues the "
        "guide best-effort. Manual: guides are only issued through the "
        "explicit action and printing is blocked until then.",
    )
