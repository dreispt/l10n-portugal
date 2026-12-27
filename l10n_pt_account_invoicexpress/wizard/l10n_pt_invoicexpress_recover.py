# Copyright (C) 2026 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import exceptions, fields, models


class L10nPtInvoicexpressRecover(models.TransientModel):
    _name = "l10n.pt.invoicexpress.recover"
    _description = "Recover an InvoiceXpress document diverged from Odoo"

    document_reference = fields.Char(
        string="Document Number or URL",
        required=True,
        help="The InvoiceXpress document number (e.g. FT OSI-A/35), "
        "its numeric id, or the backoffice URL.",
    )

    def action_recover(self):
        """Fetch the remote document, validate it against the source
        record, and adopt it into Odoo's fiscal registry."""
        self.ensure_one()
        model = self.env.context.get("active_model")
        record = self.env[model].browse(self.env.context.get("active_id", 0))
        if model not in ("account.move", "account.payment") or not record:
            raise exceptions.UserError(
                self.env._("Recovery is only available from an invoice or a payment.")
            )
        if record.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._("This document already carries a fiscal document.")
            )
        provider = record._l10n_pt_provider()
        if provider is None or provider.code != "invoicexpress":
            raise exceptions.UserError(
                self.env._("Recovery is only available for InvoiceXpress documents.")
            )
        if model == "account.move":
            number = provider._recover_document(record, self.document_reference)
        else:
            number = provider._recover_receipt(record, self.document_reference)
        return {
            "type": "ir.actions.act_window",
            "res_model": model,
            "res_id": record.id,
            "view_mode": "form",
            "target": "current",
            "context": {"l10n_pt_recovered": number},
        }
