# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.addons.l10n_pt_fiscal_provider.tests.common import FiscalDocumentWorkflow


class AccountFiscalWorkflow(FiscalDocumentWorkflow):
    def _check_invoice_workflow(
        self, invoice, provider, doc_type, *, reason="Issued in error"
    ):
        invoice.action_post()
        self.assertEqual(invoice.state, "posted")
        row = self._assert_issued_fiscal_row(invoice, provider, "invoice", doc_type)
        self._assert_fiscal_source_identity(invoice, row)

        invoice.with_context(l10n_pt_doc_cancel_reason=reason).button_cancel()
        self.assertEqual(invoice.state, "cancel")
        self.assertEqual(row.state, "cancel")
        self._assert_fiscal_source_identity(invoice, row)

    def _check_receipt_workflow(self, invoice, provider, doc_type="RG"):
        invoice.action_post()
        action = (
            self.env["account.payment.register"]
            .with_context(
                active_model="account.move",
                active_ids=invoice.ids,
                dont_redirect_to_payments=False,
            )
            .create({})
            .action_create_payments()
        )
        payment = self.env["account.payment"].browse(action["res_id"])
        row = self._assert_issued_fiscal_row(payment, provider, "receipt", doc_type)
        self._assert_fiscal_source_identity(payment, row)
        self.assertEqual(row.currency_id, payment.currency_id)
        self.assertEqual(
            row.currency_id.compare_amounts(row.amount_total, payment.amount), 0
        )

        row.cancel_reason = "Issued in error"
        row.action_cancel_document()
        self.assertEqual(row.state, "cancel")
        self._assert_fiscal_source_identity(payment, row)
