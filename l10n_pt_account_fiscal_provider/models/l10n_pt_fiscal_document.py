# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import exceptions, models


class L10nPtFiscalDocument(models.Model):
    _inherit = "l10n_pt.fiscal.document"

    def action_cancel_document(self):
        """Void only the remote document behind this registry row."""
        self.ensure_one()
        self.check_access("write")
        if self.state != "done":
            raise exceptions.UserError(
                self.env._("%s is not an issued fiscal document.", self.display_name)
            )
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider(
            self.provider, company=self.company_id
        )
        if not provider:
            raise exceptions.UserError(
                self.env._(
                    "The %(provider)s legal document provider is not installed.",
                    provider=self.provider,
                )
            )
        provider.with_context(
            l10n_pt_doc_cancel_reason=self.cancel_reason
        )._cancel_fiscal_document_row(self)

    def _invalidate_cancelled_pdf(self, extra_attachments=None):
        extra_attachments = dict(extra_attachments or {})
        attachments = self.env["ir.attachment"]
        moves = self.env["account.move"]
        for document in self:
            related = document._get_source_record()
            if not related:
                continue
            extra = attachments
            remote_id = str(document.doc_remote_id or "")
            if (
                related._name == "account.move"
                and str(related.l10n_pt_doc_id or "") == remote_id
            ):
                moves |= related
                extra = related.invoice_pdf_report_id
            elif (
                related._name == "account.payment"
                and document.document_kind == "receipt"
            ):
                # Look up only the printed artifacts owned by this payment.
                payment = related.sudo()
                if payment.name:
                    extra |= payment._l10n_pt_cached_pdf_attachment(
                        f"{payment.name}-receipts.pdf"
                    )
                if str(payment.l10n_pt_doc_id or "") == remote_id:
                    extra |= payment._l10n_pt_cached_pdf_attachment(
                        f"{payment.l10n_pt_doc_number or remote_id}.pdf"
                    )
            if extra:
                extra_attachments[document.id] = (
                    extra_attachments.get(document.id, attachments) | extra
                )
        super()._invalidate_cancelled_pdf(extra_attachments=extra_attachments)
        # Detaching a field-backed attachment does not clear the move's cache.
        moves.invalidate_recordset(["invoice_pdf_report_id", "invoice_pdf_report_file"])
