# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def _prepare_invoicexpress_vals(self):
        # The picking customer comments are the delivery instructions the
        # carrier must see; the InvoiceXpress observations print on the
        # certified document, unlike the internal picking note.
        vals = super()._prepare_invoicexpress_vals()
        if self.customer_note:
            for doc_vals in vals.values():
                doc_vals["observations"] = self.customer_note
        return vals
