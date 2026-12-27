# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from io import BytesIO
from unittest.mock import Mock, patch

from odoo.exceptions import UserError
from odoo.tests import common
from odoo.tools.pdf import PdfFileWriter

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from .invoicexpress_mock import mock_request_side_effect, mock_response

PDF_URL = (
    "https://invoicexpress-documents-pdfs.s3.eu-west-1.amazonaws.com"
    "/documents/277321714.pdf?X-Amz-Signature=fixture"
)
PDF_SERVICE_URL = (
    "https://pdf-service-production.s3.eu-west-1.amazonaws.com"
    "/invoices/89310/277321714/production-89310-Invoice-277321714.pdf"
    "?X-Amz-Signature=fixture"
)


@common.tagged("-at_install", "post_install")
class TestInvoiceXpressPdf(AccountTestInvoicingCommon):
    """The certified PDF comes from api/pdf and is cached on the invoice."""

    def setUp(self):
        super().setUp()
        self.journal = self.company_data["default_journal_sale"]
        self.journal.write({"invoicexpress_doc_type": "invoice_receipt"})
        pt_country = self.env.ref("base.pt")
        self.provider_record = (
            self.env["l10n_pt.fiscal.provider"]
            .sudo()
            .create({"name": "InvoiceXpress", "code": "invoicexpress"})
        )
        self.env.company.write(
            {
                "country_id": pt_country.id,
                "account_fiscal_country_id": pt_country.id,
                "invoicexpress_provider_id": self.provider_record.id,
            }
        )
        self.provider_record.sudo().write(
            {
                "invoicexpress_account_name": "SYNTHETIC",
                "invoicexpress_api_key": "TEST-KEY",
            }
        )

    def test_print_waits_for_pdf_then_caches_it(self):
        """A pending PDF errors once, then prints and caches the download."""
        pdf = self._make_pdf()
        invoice = self._issued_invoice()
        pending = mock_response({}, status_code=202)
        ready = mock_response({"output": {"pdfUrl": PDF_URL}}, status_code=200)
        download = Mock(status_code=200, content=pdf)
        report = self.env["ir.actions.report"].with_context(force_report_rendering=True)
        with (
            patch("requests.request") as mock_request,
            patch("requests.get", return_value=download) as mock_get,
        ):
            mock_request.side_effect = [pending, ready]
            # The provider is still generating the document.
            with self.assertRaisesRegex(UserError, "still being generated"):
                invoice._l10n_pt_ensure_document_pdf()
            mock_get.assert_not_called()
            # Once ready, the signed URL is downloaded and becomes the
            # invoice's reference document.
            invoice._l10n_pt_ensure_document_pdf()
            invoice.invalidate_recordset()
            self.assertTrue(invoice.invoice_pdf_report_id)
            # Printing again reuses the cached document: no further HTTP.
            content, report_type = report._render_qweb_pdf(
                "account.account_invoices", invoice.ids
            )
            self.assertEqual(content, pdf)
            self.assertEqual(report_type, "pdf")
            content, _ = report._render_qweb_pdf(
                "account.account_invoices", invoice.ids
            )
            self.assertEqual(content, pdf)
        self.assertEqual(mock_request.call_count, 2)
        for call in mock_request.call_args_list:
            self.assertEqual(call.args[0], "GET")
            self.assertTrue(
                call.args[1].startswith("https://SYNTHETIC.app.invoicexpress.com/"),
                call.args[1],
            )
            self.assertTrue(
                call.args[1].endswith("/api/pdf/277321714.json"), call.args[1]
            )
        mock_get.assert_called_once_with(PDF_URL, timeout=15, allow_redirects=False)

    def test_print_legacy_pdf_requires_a_verified_issuer(self):
        """A legacy issued invoice whose account was never recorded
        cannot fetch its uncached PDF until a system administrator
        verifies the issuing account — and a locally cancelled row only
        verifies when the remote document is cancelled too."""
        pdf = self._make_pdf()
        invoice = self._issued_invoice(issuing_account=False)
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .create_fiscal_doc(
                {
                    "provider": "invoicexpress",
                    "provider_account": "-",
                    "company_id": invoice.company_id.id,
                    "doc_type": "FR",
                    "document_kind": "invoice",
                    "doc_remote_id": invoice.l10n_pt_doc_id,
                    "name": "FR MYSEQ/123",
                    "currency_id": invoice.currency_id.id,
                    "state": "cancel",
                },
                source=invoice,
                backfill=True,
            )
        )
        metadata = mock_response({"output": {"pdfUrl": PDF_URL}})
        failed_download = Mock(status_code=403, content=pdf)
        with (
            patch("requests.request", return_value=metadata) as mock_request,
            patch("requests.get", return_value=failed_download) as mock_get,
            self.assertRaisesRegex(
                UserError, "Verify the issuing InvoiceXpress account"
            ),
        ):
            invoice.action_l10n_pt_print_pdf()
        mock_request.assert_not_called()
        mock_get.assert_not_called()

        # A remote document still live cannot vouch for a locally
        # cancelled row.
        live = mock_response(
            {
                "invoice_receipt": {
                    "id": int(invoice.l10n_pt_doc_id),
                    "inverted_sequence_number": "MYSEQ/123",
                    "status": "final",
                }
            }
        )
        with (
            patch("requests.request", return_value=live) as mock_request,
            self.assertRaisesRegex(UserError, "does not match"),
        ):
            document.action_invoicexpress_verify_issuing_account()
        mock_request.assert_called_once()
        self.assertEqual(mock_request.call_args[0][0], "GET")
        self.assertIn(
            f"/invoice_receipts/{invoice.l10n_pt_doc_id}.json",
            mock_request.call_args[0][1],
        )
        document.invalidate_recordset()
        self.assertEqual(document.provider_account, "-")
        self.assertEqual(document.state, "cancel")

        # Once the remote document is cancelled too, verification
        # stamps the account and the row stays cancelled.
        cancelled = mock_response(
            {
                "invoice_receipt": {
                    "id": int(invoice.l10n_pt_doc_id),
                    "inverted_sequence_number": "MYSEQ/123",
                    "status": "canceled",
                }
            }
        )
        with patch("requests.request", return_value=cancelled):
            document.action_invoicexpress_verify_issuing_account()
        document.invalidate_recordset()
        self.assertEqual(document.provider_account, "synthetic")
        self.assertEqual(document.state, "cancel")

        # With the issuer known, the uncached PDF downloads and caches.
        download = Mock(status_code=200, content=pdf)
        with (
            patch("requests.request", return_value=metadata),
            patch("requests.get", return_value=download),
        ):
            invoice.action_l10n_pt_print_pdf()
        invoice.invalidate_recordset()
        self.assertTrue(invoice.invoice_pdf_report_id)

    def test_print_after_account_change_reuses_cached_pdf(self):
        """A cached provider PDF keeps printing after the InvoiceXpress
        account changes, but a fresh download is refused until the
        original account is configured again."""
        pdf = self._make_pdf()
        invoice = self._issued_invoice()
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .create_fiscal_doc(
                {
                    "provider": "invoicexpress",
                    "provider_account": "synthetic",
                    "company_id": invoice.company_id.id,
                    "doc_type": "FR",
                    "document_kind": "invoice",
                    "doc_remote_id": invoice.l10n_pt_doc_id,
                    "name": "FR MYSEQ/123",
                    "currency_id": invoice.currency_id.id,
                },
                source=invoice,
                backfill=True,
            )
        )
        metadata = mock_response({"output": {"pdfUrl": PDF_URL}})
        download = Mock(status_code=200, content=pdf)
        with (
            patch("requests.request", return_value=metadata),
            patch("requests.get", return_value=download),
        ):
            invoice.action_print_pdf()
        invoice.invalidate_recordset()
        self.assertTrue(invoice.invoice_pdf_report_id)

        self.provider_record.sudo().write({"invoicexpress_account_name": "DIFFERENT"})

        # The stored PDF still serves the print: the account check only
        # guards remote requests, never cached content.
        report = self.env["ir.actions.report"].with_context(force_report_rendering=True)
        with (
            patch("requests.request") as mock_request,
            patch("requests.get") as mock_get,
        ):
            content, report_type = report._render_qweb_pdf(
                "account.account_invoices", invoice.ids
            )
            self.assertEqual(content, pdf)
            self.assertEqual(report_type, "pdf")
            mock_request.assert_not_called()
            mock_get.assert_not_called()

        # With the cache gone, fetching the PDF remotely is refused
        # before any HTTP call.
        document.pdf_attachment_id = False
        invoice.invoice_pdf_report_file = False
        invoice.message_main_attachment_id = False
        invoice.invalidate_recordset()
        with (
            patch("requests.request") as mock_request,
            patch("requests.get") as mock_get,
            self.assertRaisesRegex(UserError, "Configure the original account"),
        ):
            invoice.action_l10n_pt_print_pdf()
        mock_request.assert_not_called()
        mock_get.assert_not_called()

    def test_cancel_replaces_pre_annulment_pdf_when_printed(self):
        """Cancelling an invoice invalidates the original PDF preview;
        printing it afterwards downloads and pins the annulled copy."""
        issued_pdf = self._make_pdf(200)
        annulled_pdf = self._make_pdf(300)
        invoice = self._issued_invoice()
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .create_fiscal_doc(
                {
                    "provider": "invoicexpress",
                    "provider_account": "synthetic",
                    "company_id": invoice.company_id.id,
                    "doc_type": "FR",
                    "document_kind": "invoice",
                    "doc_remote_id": invoice.l10n_pt_doc_id,
                    "name": "FR MYSEQ/123",
                    "currency_id": invoice.currency_id.id,
                },
                source=invoice,
                backfill=True,
            )
        )
        metadata = mock_response({"output": {"pdfUrl": PDF_URL}})
        issued_download = Mock(status_code=200, content=issued_pdf)
        with (
            patch("requests.request", return_value=metadata),
            patch("requests.get", return_value=issued_download),
        ):
            invoice.action_print_pdf()
        invoice.invalidate_recordset()
        issued_attachment = invoice.message_main_attachment_id
        self.assertEqual(bytes(issued_attachment.raw), issued_pdf)
        document.pdf_attachment_id = issued_attachment

        with patch("requests.request") as mock_request:
            mock_request.side_effect = mock_request_side_effect
            invoice.with_context(
                l10n_pt_doc_cancel_reason="Emitida por engano"
            ).button_cancel()
        document.invalidate_recordset()
        issued_attachment.invalidate_recordset()

        # The pre-annulment PDF is kept as a detached audit artifact,
        # but is no longer presented as the invoice's current document.
        self.assertEqual(invoice.state, "cancel")
        self.assertFalse(invoice.invoice_pdf_report_id)
        self.assertNotEqual(invoice.message_main_attachment_id, issued_attachment)
        self.assertFalse(document.pdf_attachment_id)
        self.assertIn("detached", issued_attachment.name)

        annulled_download = Mock(status_code=200, content=annulled_pdf)
        with (
            patch("requests.request", return_value=metadata),
            patch("requests.get", return_value=annulled_download),
        ):
            invoice.action_l10n_pt_print_pdf()
        invoice.invalidate_recordset()
        document.invalidate_recordset()

        annulled_attachment = invoice.message_main_attachment_id
        self.assertNotEqual(annulled_attachment, issued_attachment)
        self.assertEqual(bytes(annulled_attachment.raw), annulled_pdf)
        self.assertEqual(document.pdf_attachment_id, annulled_attachment)

    def test_print_accepts_pdf_service_bucket(self):
        """The pdf-service S3 bucket is an allowed download host."""
        invoice = self._issued_invoice()
        metadata = mock_response({"output": {"pdfUrl": PDF_SERVICE_URL}})
        download = Mock(status_code=200, content=self._make_pdf())
        with (
            patch("requests.request", return_value=metadata),
            patch("requests.get", return_value=download) as mock_get,
        ):
            invoice._l10n_pt_ensure_document_pdf()
        mock_get.assert_called_once_with(
            PDF_SERVICE_URL, timeout=15, allow_redirects=False
        )
        self.assertTrue(invoice.invoice_pdf_report_id)

    def test_print_rejects_untrusted_pdf_urls(self):
        """Unsafe or untrusted signed URLs are never downloaded."""
        for pdf_url in (
            "http://invoicexpress-documents-pdfs.s3.eu-west-1.amazonaws.com/documents/invoice.pdf",
            "https://user:pass@invoicexpress-documents-pdfs.s3.eu-west-1.amazonaws.com/documents/invoice.pdf",
            "https://pdf-service-production.s3.eu-west-1.amazonaws.com:8443/invoices/1.pdf",
            "https://attacker.example/documents/invoice.pdf?X-Amz-Signature=fixture",
            "https://invoicexpress-documents-pdfs.s3.eu-west-1.amazonaws.com/documents/invoice.pdf?api_key=secret",
        ):
            with self.subTest(pdf_url=pdf_url):
                invoice = self._issued_invoice()
                metadata = mock_response({"output": {"pdfUrl": pdf_url}})
                with (
                    patch("requests.request", return_value=metadata),
                    patch("requests.get") as mock_get,
                ):
                    with self.assertRaisesRegex(
                        UserError, "The legal document PDF is unavailable"
                    ):
                        invoice._l10n_pt_ensure_document_pdf()
                    mock_get.assert_not_called()

    def test_print_rejects_invalid_signed_url_responses(self):
        """A signed URL that fails or does not return a PDF is not cached."""
        metadata = mock_response({"output": {"pdfUrl": PDF_URL}})
        for download in (
            Mock(status_code=403, content=self._make_pdf()),
            Mock(status_code=200, content=b"not a pdf"),
        ):
            with self.subTest(status_code=download.status_code):
                invoice = self._issued_invoice()
                with (
                    patch("requests.request", return_value=metadata),
                    patch("requests.get", return_value=download),
                    self.assertRaisesRegex(
                        UserError, "The legal document PDF is unavailable"
                    ),
                ):
                    invoice._l10n_pt_ensure_document_pdf()
                self.assertFalse(invoice.invoice_pdf_report_id)

    def _issued_invoice(self, doc_id="277321714", *, issuing_account="synthetic"):
        """Return a posted invoice marked as issued by InvoiceXpress."""
        invoice = self.init_invoice(
            "out_invoice", amounts=[1000], post=True, journal=self.journal
        )
        invoice.write(
            {
                "l10n_pt_doc_provider_id": self.provider_record.id,
                "l10n_pt_doc_type": "FR",
                "l10n_pt_doc_id": doc_id,
                "invoicexpress_issued_account": issuing_account,
            }
        )
        return invoice

    def _make_pdf(self, size=200):
        """Return the bytes of a valid one-page blank PDF."""
        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(size, size)
        writer.write(buffer)
        return buffer.getvalue()
