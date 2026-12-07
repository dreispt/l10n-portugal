# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import exceptions, models


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    def unlink(self):
        # A receipt is a fiscal document attesting the payment: while
        # one is active the settlement cannot change underneath it.
        # Void the receipt first, then unreconcile. Raising inside
        # unlink is the feature: it is the only chokepoint every
        # unreconcile path goes through.
        # pylint: disable=no-raise-unlink
        invoices = self._l10n_pt_receipt_invoices()
        if invoices:
            raise exceptions.UserError(
                self.env._(
                    "Cannot unreconcile %(docs)s: a payment receipt is "
                    "already issued for them. Void the receipt first, "
                    "then retry.",
                    docs=", ".join(invoices.mapped("name")),
                )
            )
        return super().unlink()

    def _l10n_pt_receipt_invoices(self):
        """Invoices on either side of these partials with an active
        payment receipt."""
        moves = self.env["account.move"]
        for partial in self:
            for line in (partial.debit_move_id, partial.credit_move_id):
                move = line.move_id
                if move.move_type == "out_invoice" and move.state == "posted":
                    moves |= move
        if not moves:
            return moves
        receipts = (
            self.env["l10n_pt.invoice.receipt"]
            .sudo()
            .search(
                self.env["l10n_pt.invoice.receipt"]._l10n_pt_active_domain()
                + [("invoice_id", "in", moves.ids)]
            )
        )
        return receipts.mapped("invoice_id")
