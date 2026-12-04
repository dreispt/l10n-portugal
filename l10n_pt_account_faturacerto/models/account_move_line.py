# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    l10n_pt_faturacerto_linha_id = fields.Integer(
        string="FaturaCerto Line ID",
        readonly=True,
        copy=False,
        help="Remote line id of the issued FaturaCerto document; used to "
        "link credit-note lines to the lines they rectify.",
    )
