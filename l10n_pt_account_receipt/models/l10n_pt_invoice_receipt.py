# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, exceptions, fields, models


class L10nPtInvoiceReceipt(models.Model):
    _name = "l10n_pt.invoice.receipt"
    _description = "Invoice Receipt"
    _inherit = ["mail.thread"]  # noqa: RUF012
    _order = "id desc"

    name = fields.Char(default=lambda self: self._l10n_pt_receipt_name())
    invoice_id = fields.Many2one(
        "account.move",
        required=True,
        index=True,
        ondelete="cascade",
    )
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
    )
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("done", "Done"),
            ("cancel", "Cancelled"),
        ],
        default="draft",
        index=True,
        tracking=True,
    )
    remote_id = fields.Char(
        string="Provider Receipt ID",
        index=True,
        help="Identifier assigned by the issuing provider.",
    )
    payment_date = fields.Date(index=True)
    currency_id = fields.Many2one(
        "res.currency",
        required=True,
        default=lambda self: self.env.company.currency_id,
    )
    amount_total = fields.Monetary(string="Total")
    amount_withholding = fields.Monetary(string="Withholding")
    payment_method = fields.Char(
        help="Payment method of the source payment at issuance time.",
    )
    referencia_externa = fields.Char()
    partial_reconcile_ids = fields.Many2many(
        "account.partial.reconcile",
        string="Reconciliations",
        readonly=True,
        help="The reconcile lines that settled the invoice.",
    )
    pdf_attachment_id = fields.Many2one(
        "ir.attachment",
        string="PDF",
        readonly=True,
        copy=False,
        help="Receipt PDF attachment; populated by the receipt report.",
    )

    def _l10n_pt_receipt_name(self):
        """Next receipt name from the sequence.

        Providers or localizations can override to source the number
        elsewhere (e.g. a provider-issued document number).
        """
        return (
            self.env["ir.sequence"].sudo().next_by_code("l10n_pt.invoice.receipt")
            or "/"
        )

    @api.model
    def _l10n_pt_active_domain(self):
        """Domain matching receipts that are not cancelled."""
        return [
            "|",
            ("state", "!=", "cancel"),
            ("state", "=", False),
        ]

    def _l10n_pt_is_active(self):
        """Whether this receipt is not cancelled."""
        self.ensure_one()
        return self.state != "cancel"

    def _l10n_pt_pdf_action(self):
        """Return an action downloading this receipt's cached PDF."""
        self.ensure_one()
        attachment = self.pdf_attachment_id
        if not attachment:
            raise exceptions.UserError(
                self.env._(
                    "No PDF is cached for payment receipt %(doc)s.",
                    doc=self.display_name,
                )
            )
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "self",
        }
