# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    invoicexpress_quotation_policy = fields.Selection(
        related="company_id.invoicexpress_provider_id.quotation_policy",
        readonly=False,
    )
