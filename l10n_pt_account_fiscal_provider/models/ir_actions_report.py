# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import models


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _l10n_pt_fiscal_report_names(self):
        return super()._l10n_pt_fiscal_report_names() + (
            "account.report_invoice",
            "account.report_invoice_with_payments",
            "account.report_payment_receipt",
        )
