# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import os
from uuid import uuid4

from odoo import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from .sandbox_common import InvoiceXpressSandboxWorkflow


@tagged("-standard", "-at_install", "post_install", "invoicexpress_live_sandbox")
class TestInvoiceXpressLiveSandbox(
    InvoiceXpressSandboxWorkflow, AccountTestInvoicingCommon
):
    @mute_logger(
        "odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress",
        "urllib3.connectionpool",
    )
    def test_invoice_and_payment_receipt(self):
        """Post and pay one sandbox invoice, verify both PDFs, then cancel both."""
        invoice, provider = self._make_sandbox_invoice()

        def verify(row, state):
            self.assertEqual(
                row.provider_account, provider.invoicexpress_test_account_name.lower()
            )
            remote = self._read_sandbox_invoice(invoice, provider)
            self.assertEqual(f"FT {remote['inverted_sequence_number']}", row.name)
            expected = "final" if state == "done" else "canceled"
            self.assertEqual(remote["status"], expected)

        self._check_live_document_workflow(
            invoice,
            provider,
            "invoice",
            "FT",
            issue=invoice.action_post,
            fetch_pdf=invoice._l10n_pt_ensure_document_pdf,
            cancel=lambda: self._cancel_sandbox_invoice(invoice, provider),
            verify=verify,
            after_pdf=lambda: self._check_payment_receipt(invoice, provider),
        )
        self.assertEqual(invoice.state, "cancel")

    def _check_payment_receipt(self, invoice, provider):
        payment = self.env["account.payment"]
        try:
            action = (
                self.env["account.payment.register"]
                .with_context(
                    active_model="account.move",
                    active_ids=invoice.ids,
                    dont_redirect_to_payments=False,
                )
                .create({"communication": invoice.ref})
                .action_create_payments()
            )
            payment = self.env["account.payment"].browse(action["res_id"])

            def verify(row, state):
                self.assertEqual(
                    row.provider_account,
                    provider.invoicexpress_test_account_name.lower(),
                )
                response = provider._call(
                    invoice.journal_id, f"receipts/{row.doc_remote_id}.json"
                )
                remote = response.json()["receipt"]
                self.assertEqual(str(remote["id"]), row.doc_remote_id)
                self.assertEqual(f"RG {remote['inverted_sequence_number']}", row.name)
                if state == "cancel":
                    self.assertEqual(remote["status"], "canceled")
                else:
                    self.assertIn(remote["status"], ("final", "settled"))

            self._check_live_document_workflow(
                payment,
                provider,
                "receipt",
                "RG",
                issue=payment.action_l10n_pt_issue_receipt,
                fetch_pdf=payment._l10n_pt_ensure_document_pdf,
                cancel=payment.with_context(
                    l10n_pt_doc_cancel_reason="Odoo sandbox issuance test"
                ).action_cancel,
                verify=verify,
            )
        finally:
            if payment and not payment.l10n_pt_doc_id and payment.state != "canceled":
                payment.action_cancel()

    def _make_sandbox_invoice(self):
        provider = self._make_sandbox_provider(
            invoice_policy="manual", receipt_policy="manual"
        )
        series_name = os.environ.get("INVOICEXPRESS_SANDBOX_SERIES")
        company = self.env.company
        journal = self.company_data["default_journal_sale"]
        journal.write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "invoicexpress_doc_type": "invoice",
                "l10n_pt_doc_series_family_id": False,
            }
        )
        series = self.env["l10n_pt.fiscal.series"]
        if series_name:
            provider.action_l10n_pt_sync_series()
            series = series.search(
                [
                    ("provider_id", "=", provider.id),
                    ("company_id", "=", company.id),
                    ("doc_type", "=", "FT"),
                    ("code", "=", series_name),
                ]
            )
            self.assertEqual(
                len(series), 1, "Configure exactly one registered sandbox FT series."
            )
            journal.l10n_pt_doc_series_family_id = series.family_id
        reference = f"ODOO-SANDBOX-{uuid4().hex}"
        partner = self.env["res.partner"].create(
            {
                "name": "Odoo Sandbox Customer",
                "country_id": company.country_id.id,
                "ref": reference,
            }
        )
        tax = self._make_sandbox_tax()
        invoice = self._create_invoice(
            partner_id=partner,
            journal_id=journal,
            ref=reference,
            invoice_line_ids=[
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "price_unit": 1,
                        "tax_ids": [Command.set(tax.ids)],
                    }
                )
            ],
        )
        self.assertEqual(invoice._l10n_pt_doc_series_for("FT"), series)
        return invoice, provider

    def _read_sandbox_invoice(self, invoice, provider):
        remote_id = invoice.l10n_pt_doc_id
        response = provider._call(invoice.journal_id, f"invoices/{remote_id}.json")
        remote = response.json()["invoice"]
        self.assertEqual(str(remote["id"]), str(remote_id))
        self.assertEqual(
            remote["reference"], invoice.ref, "Not this test run's invoice."
        )
        return remote

    def _cancel_sandbox_invoice(self, invoice, provider):
        self._read_sandbox_invoice(invoice, provider)
        invoice.with_context(
            l10n_pt_doc_cancel_reason="Odoo sandbox issuance test"
        ).button_cancel()
