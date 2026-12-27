# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    invoicexpress_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="InvoiceXpress Provider",
        help="The InvoiceXpress provider account serving this company. "
        "InvoiceXpress accounts are per company: each company links to "
        "its own provider record, which carries the account credentials "
        "and the document issuance policies.",
    )
