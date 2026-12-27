# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_pt_doc_is_valid_transport_default = fields.Boolean(
        string="Invoices as Transport Documents",
        help="New customer invoices double as transport documents: the "
        "observations gain the transport mentions required for the "
        "invoice to legally accompany the goods.",
    )
