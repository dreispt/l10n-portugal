# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging

from odoo import api, exceptions, fields, models
from odoo.api import ormcache

_logger = logging.getLogger(__name__)


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_pt_receipt_id = fields.Many2one(
        "l10n_pt.invoice.receipt",
        string="Payment Receipt",
        readonly=True,
    )
    l10n_pt_receipt_eligible = fields.Boolean(
        string="Receipt Eligible",
        compute="_compute_l10n_pt_receipt_eligible",
        help="The invoice is fully paid through a provider-issued "
        "document and has no active payment receipt yet.",
    )
    l10n_pt_receipt_state = fields.Selection(
        selection=[
            ("not_applicable", "Not Applicable"),
            ("not_settled", "Not Settled"),
            ("can_be_settled", "Can Be Settled"),
            ("settled", "Settled"),
        ],
        string="Receipt State",
        compute="_compute_l10n_pt_receipt_state",
        help="Not Applicable: the invoice cannot get a payment receipt. "
        "Not Settled: it is still awaiting payment. Can Be Settled: "
        "it is fully paid and a receipt can be issued. Settled: an "
        "active receipt is registered.",
    )

    @api.depends("l10n_pt_receipt_state")
    def _compute_l10n_pt_receipt_eligible(self):
        for move in self:
            move.l10n_pt_receipt_eligible = (
                move.l10n_pt_receipt_state != "settled"
                and move._l10n_pt_receipt_is_eligible()
            )

    def _compute_l10n_pt_receipt_state(self):
        for move in self:
            receipt = move.l10n_pt_receipt_id
            if receipt and receipt._l10n_pt_is_active():
                state = "settled"
            elif move._l10n_pt_receipt_scope() and move.payment_state == "paid":
                state = "can_be_settled"
            elif move._l10n_pt_receipt_pending_payment():
                state = "not_settled"
            else:
                state = "not_applicable"
            move.l10n_pt_receipt_state = state

    # -- Actions -------------------------------------------------------------

    def action_l10n_pt_issue_receipts(self):
        """Issue receipts for every eligible invoice in the recordset.

        Per-invoice savepoints: one provider failure does not stop the
        sweep. Failures are logged and reported back to the user.
        """
        candidates = self.env["account.move"].search(
            self._l10n_pt_receipt_eligible_domain() + [("id", "in", self.ids)]
        )
        issued = self.env["account.move"]
        failed = []
        for move in candidates:
            if move.l10n_pt_receipt_id or not move._l10n_pt_receipt_is_eligible():
                continue
            try:
                with self.env.cr.savepoint():
                    provider = move._l10n_pt_receipt_provider()
                    receipt = provider.create_receipt(move)
                    if receipt:
                        move.l10n_pt_receipt_id = receipt
                    move.invalidate_recordset(["l10n_pt_receipt_state"])
                issued |= move
            except Exception as error:
                _logger.exception("Payment receipt for %s failed", move.display_name)
                failed.append(f"{move.display_name}: {error}")
        if failed:
            raise exceptions.UserError(
                self.env._(
                    "Receipts could not be issued for:\n%(errors)s",
                    errors="\n".join(failed),
                )
            )
        if not issued:
            return
        return self._l10n_pt_receipt_notify(
            self.env._(
                "Receipts issued for %(count)s invoice(s).",
                count=len(issued),
            )
        )

    def action_l10n_pt_print_receipt(self):
        """Issue the receipt when missing and return its PDF."""
        self.ensure_one()
        receipt = self.l10n_pt_receipt_id
        if not receipt or not receipt._l10n_pt_is_active():
            if not self._l10n_pt_receipt_is_eligible():
                raise exceptions.UserError(
                    self.env._(
                        "%(invoice)s has no payment receipt to print: it "
                        "is not fully paid or its provider does not "
                        "support receipts.",
                        invoice=self.display_name,
                    )
                )
            provider = self._l10n_pt_receipt_provider()
            receipt = provider.create_receipt(self)
            if not receipt:
                raise exceptions.UserError(
                    self.env._(
                        "The provider did not register a receipt for %(invoice)s.",
                        invoice=self.display_name,
                    )
                )
            self.l10n_pt_receipt_id = receipt
            self.invalidate_recordset(["l10n_pt_receipt_state"])
        return receipt._l10n_pt_pdf_action()

    def action_l10n_pt_view_receipt(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Payment Receipt"),
            "res_model": "l10n_pt.invoice.receipt",
            "res_id": self.l10n_pt_receipt_id.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_l10n_pt_void_receipt(self):
        """Void the invoice's active receipt through its provider.

        This is the explicit counterpart of the unreconcile block: the
        receipt must be annulled before the settlement can change.
        """
        self.ensure_one()
        receipt = self.l10n_pt_receipt_id
        if not receipt:
            raise exceptions.UserError(
                self.env._(
                    "%(invoice)s has no payment receipt to void.",
                    invoice=self.display_name,
                )
            )
        provider = self._l10n_pt_receipt_provider()
        if not provider:
            raise exceptions.UserError(
                self.env._(
                    "Cannot void the payment receipt of %(invoice)s: no "
                    "receipt provider is registered for it.",
                    invoice=self.display_name,
                )
            )
        provider.cancel_receipt(self)
        self.l10n_pt_receipt_id = False
        self.invalidate_recordset(["l10n_pt_receipt_state"])
        return self._l10n_pt_receipt_notify(
            self.env._(
                "Receipt voided for %(invoice)s.",
                invoice=self.display_name,
            )
        )

    def button_draft(self):
        result = super().button_draft()
        self._l10n_pt_receipt_void_unpaid_deferred()
        return result

    def button_cancel(self):
        result = super().button_cancel()
        self._l10n_pt_receipt_void_unpaid_deferred()
        return result

    # -- Void ----------------------------------------------------------------

    def _l10n_pt_receipt_void_unpaid_deferred(self):
        self.invalidate_recordset()
        self._l10n_pt_receipt_void_unpaid()

    def _l10n_pt_receipt_void_unpaid(self):
        """Void active receipts of invoices that are no longer paid."""
        for move in self:
            if move.state == "posted" and move.payment_state == "paid":
                continue
            receipt = move._l10n_pt_active_receipt()
            if not receipt:
                continue
            provider = move._l10n_pt_receipt_provider()
            if not provider:
                _logger.warning(
                    "Cannot void receipt %s of %s: no receipt provider",
                    receipt.display_name,
                    move.display_name,
                )
                continue
            try:
                with self.env.cr.savepoint():
                    provider.cancel_receipt(move)
                if move.l10n_pt_receipt_id == receipt:
                    move.l10n_pt_receipt_id = False
                    move.invalidate_recordset(["l10n_pt_receipt_state"])
            except Exception:
                _logger.exception(
                    "Voiding the payment receipt of %s failed",
                    move.display_name,
                )

    # -- Private helpers -----------------------------------------------------

    def _l10n_pt_active_receipt(self):
        """The invoice's active (non-cancelled) receipt, if any."""
        self.ensure_one()
        Receipt = self.env["l10n_pt.invoice.receipt"].sudo()
        return Receipt.search(
            Receipt._l10n_pt_active_domain() + [("invoice_id", "=", self.id)],
            order="id desc",
            limit=1,
        )

    def _l10n_pt_receipt_notify(self, message):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Payment Receipts"),
                "message": message,
                "type": "success",
                "sticky": False,
            },
        }

    # -- Eligibility ---------------------------------------------------------

    def _l10n_pt_receipt_pending_payment(self):
        """Receipt-scoped invoice still awaiting full payment."""
        self.ensure_one()
        return self._l10n_pt_receipt_scope() and self.payment_state not in (
            "paid",
            "reversed",
        )

    def _l10n_pt_receipt_is_eligible(self):
        """Whether the invoice qualifies for a payment receipt."""
        self.ensure_one()
        return (
            self._l10n_pt_receipt_scope()
            and self.payment_state == "paid"
            and self._l10n_pt_has_settled_payment()
            and bool(self._l10n_pt_receipt_provider())
        )

    def _l10n_pt_has_settled_payment(self):
        """Whether an inbound payment is reconciled to this invoice.

        An invoice settled entirely by credit notes ends ``reversed``;
        mixed settlements still count here because at least one cash
        payment exists. Invoices settled only through bank-statement
        lines or manual journal items carry no ``account.payment`` and
        are not eligible — a known limitation.
        """
        self.ensure_one()
        receivable = self.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable"
        )
        if not receivable:
            return False
        partials = (
            self.env["account.partial.reconcile"]
            .sudo()
            .search(
                [
                    "|",
                    ("debit_move_id", "in", receivable.ids),
                    ("credit_move_id", "in", receivable.ids),
                ]
            )
        )
        for partial in partials:
            counterpart = (
                partial.credit_move_id
                if partial.debit_move_id in receivable
                else partial.debit_move_id
            )
            if counterpart.payment_id:
                return True
        return False

    def _l10n_pt_receipt_scope(self):
        """Posted customer invoice on a receipt-applicable journal."""
        self.ensure_one()
        return (
            self.move_type == "out_invoice"
            and self.state == "posted"
            and self.journal_id._l10n_pt_receipt_applicable()
        )

    @api.model
    def _l10n_pt_receipt_eligible_domain(self):
        """Search domain matching the cheap part of eligibility.

        Used by the batch sweep to pre-filter in SQL; provider support
        and the settled-payment check still run per record.
        """
        return [
            ("move_type", "=", "out_invoice"),
            ("state", "=", "posted"),
            ("payment_state", "=", "paid"),
            ("journal_id.l10n_pt_receipt_enabled", "=", True),
            ("journal_id.type", "=", "sale"),
            ("journal_id.company_id.account_fiscal_country_id.code", "=", "PT"),
        ]

    # -- Provider resolution -------------------------------------------------

    def _l10n_pt_receipt_provider(self):
        """The provider able to issue a receipt for this invoice.

        Providers are discovered by ``_provider_code`` duck typing and
        each decides through ``supports_receipt`` whether it issued
        this invoice — the module never inspects provider-specific
        fields itself. Void paths resolve the same way: the provider
        that issued the invoice is the one able to void its receipt.
        """
        self.ensure_one()
        for model_name in self._l10n_pt_receipt_provider_names().values():
            provider = self.env[model_name]
            if provider.supports_receipt(self):
                return provider
        return None

    @api.model
    @ormcache()
    def _l10n_pt_receipt_provider_names(self):
        """``{provider_code: model_name}`` for receipt-capable providers.

        A provider opts in by implementing ``supports_receipt``,
        ``create_receipt`` and ``cancel_receipt`` on a model carrying
        ``_provider_code`` — receipts stay provider-independent, no
        shared contract class is required.
        """
        names = {}
        for model_name in self.env.registry:
            model = self.env[model_name]
            code = getattr(model, "_provider_code", None)
            if code and all(
                hasattr(model, method)
                for method in (
                    "supports_receipt",
                    "create_receipt",
                    "cancel_receipt",
                )
            ):
                names[code] = model_name
        return names
