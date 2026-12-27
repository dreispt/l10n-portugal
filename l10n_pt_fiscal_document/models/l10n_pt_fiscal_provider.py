# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class L10nPtFiscalProvider(models.Model):
    _name = "l10n_pt.fiscal.provider"
    _description = "Legal Document Provider"
    _order = "name, id"

    name = fields.Char(required=True)
    code = fields.Selection(
        selection=[],
        readonly=True,
        copy=False,
        help="Provider adapter code; each adapter module adds its own "
        "value through ``selection_add``.",
    )
    active = fields.Boolean(default=True)
