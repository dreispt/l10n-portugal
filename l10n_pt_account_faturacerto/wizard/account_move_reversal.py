# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class AccountMoveReversal(models.TransientModel):
    _inherit = "account.move.reversal"

    def _prepare_default_reversal(self, move):
        vals = super()._prepare_default_reversal(move)
        if (
            move.l10n_pt_doc_provider_id.code == "faturacerto"
            and move.move_type == "out_invoice"
        ):
            vals["l10n_pt_faturacerto_credit_reason"] = self.reason
        return vals
