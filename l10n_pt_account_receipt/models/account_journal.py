# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    l10n_pt_receipt_enabled = fields.Boolean(
        string="Payment Receipts",
        default=True,
        help="Allow issuing fiscal payment receipts for paid customer "
        "invoices posted on this journal. Only applicable on sales "
        "journals of Portuguese companies.",
    )

    def _l10n_pt_receipt_applicable(self):
        """Whether this journal's receipt flag takes effect.

        Receipts are a Portuguese fiscal document: the flag is only
        applicable on sales journals of PT-fiscal-country companies, so
        it can default to True everywhere without enabling anything
        elsewhere.
        """
        self.ensure_one()
        return (
            self.l10n_pt_receipt_enabled
            and self.type == "sale"
            and self.country_code == "PT"
        )
