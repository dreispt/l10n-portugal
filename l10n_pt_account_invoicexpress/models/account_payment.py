# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class AccountPayment(models.Model):
    _inherit = "account.payment"

    invoicexpress_issued_account = fields.Char(
        string="Issuing InvoiceXpress Account",
        readonly=True,
        copy=False,
    )
