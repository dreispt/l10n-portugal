# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, fields, models


class L10nPtFiscalDocument(models.Model):
    _inherit = "l10n_pt.fiscal.document"

    source_picking_id = fields.Many2one(
        "stock.picking", compute="_compute_stock_source", store=True, precompute=True
    )

    @api.depends("source_model", "source_id")
    def _compute_stock_source(self):
        self._compute_source_link("source_picking_id")

    def _source_models(self):
        return super()._source_models() + ("stock.picking",)
