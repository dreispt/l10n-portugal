# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import models


class L10nPtFiscalSeries(models.Model):
    _inherit = "l10n_pt.fiscal.series"

    def _l10n_pt_series_sync_providers(self):
        journals = self.env["account.journal"].search(
            [
                ("company_id", "=", self.env.company.id),
                ("l10n_pt_doc_provider_id", "!=", False),
            ]
        )
        return super()._l10n_pt_series_sync_providers() | journals.mapped(
            "l10n_pt_doc_provider_id"
        ).filtered(lambda provider: provider.code in provider._provider_codes())
