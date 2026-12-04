# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_pt_faturacerto_api_key = fields.Char(
        string="FaturaCerto API Key",
        groups="base.group_system",
        copy=False,
    )
    l10n_pt_faturacerto_environment = fields.Selection(
        [("sandbox", "Sandbox"), ("production", "Production")],
        string="FaturaCerto Environment",
        default="sandbox",
        required=True,
    )
    l10n_pt_faturacerto_empresa_id = fields.Integer(
        string="FaturaCerto Company ID",
        help="Only for white-label partner tokens: the FaturaCerto company "
        "this Odoo company maps to. Leave empty with a company token.",
        copy=False,
    )
