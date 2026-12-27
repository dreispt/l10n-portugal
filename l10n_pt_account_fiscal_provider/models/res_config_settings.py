# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_pt_doc_is_valid_transport_default = fields.Boolean(
        related="company_id.l10n_pt_doc_is_valid_transport_default",
        readonly=False,
    )

    def action_l10n_pt_sync_document_series(self):
        self.ensure_one()
        self.check_access("read")
        return (
            self.env["l10n_pt.fiscal.series"]
            .with_company(self.company_id)
            .action_sync_from_providers()
        )
