# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, fields, models


class L10nPtFiscalProvider(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    # The guide document family is owned by the stock module; the account
    # families live in l10n_pt_account_fiscal_provider.
    guide_policy = fields.Selection(
        selection="_get_guide_policy_selection",
        string="Guides",
        default="automatic",
        required=True,
        help="Automatic: issue at picking validation, blocking on failure, "
        "and poll the PDF. On Print: printing the delivery slip issues the "
        "guide best-effort. Manual: guides are only issued through the "
        "explicit action and printing is blocked until then.",
    )

    @api.model
    def _get_guide_policy_selection(self):
        return [
            ("automatic", self.env._("Automatic")),
            ("on_print", self.env._("On Print")),
            ("manual", self.env._("Manual")),
        ]
