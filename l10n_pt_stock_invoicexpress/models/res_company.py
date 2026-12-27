# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class Company(models.Model):
    _inherit = "res.company"

    def write(self, vals):
        res = super().write(vals)
        # Linking a company to its provider account is the other event
        # that can complete the configuration; the provider-write
        # trigger covers the credentials side.
        if "invoicexpress_provider_id" in vals:
            self.invoicexpress_provider_id._update_default_doctype()
        return res
