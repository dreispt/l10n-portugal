import json
import os
from io import BytesIO
from unittest.mock import Mock, patch

import requests

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import Form, common
from odoo.tools import mute_logger
from odoo.tools.pdf import PdfFileReader, PdfFileWriter

from odoo.addons.l10n_pt_account_fiscal_provider.tests.common import (
    AccountFiscalWorkflow,
)

from . import invoicexpress_mock
from .invoicexpress_mock import mock_request_side_effect, mock_response


@common.tagged("-at_install", "post_install")
class TestInvoiceXpress(AccountFiscalWorkflow, common.TransactionCase):
    def _set_fixture_issuing_account(self, document, external_account):
        document.provider_account = external_account

    def setUp(self):
        super().setUp()
        # The mock emulates a service account: lifecycle state is
        # per-test, or one test's finalized documents leak into the
        # next test's issuances and searches.
        invoicexpress_mock._DOCUMENTS.clear()
        invoicexpress_mock._FINALIZED_DOCS.clear()
        invoicexpress_mock._RECEIPT_KEYS.clear()
        invoicexpress_mock.reset_sequences()

        self.company = self.env.company
        pt_country = self.env.ref("base.pt")
        self.provider = self.env["l10n_pt.fiscal.provider"].create(
            {"name": "InvoiceXpress", "code": "invoicexpress"}
        )
        self.company.write(
            {
                "country_id": pt_country.id,
                "account_fiscal_country_id": pt_country.id,
                "invoicexpress_provider_id": self.provider.id,
            }
        )
        self.provider.write(
            {
                "invoicexpress_account_name": "ACCOUNT",
                "invoicexpress_api_key": "APIKEY",
            }
        )
        # The PDF retry budget is real in production but must not slow
        # tests down.
        self.env = self.env(context=dict(self.env.context, l10n_pt_pdf_retry_delay=0))

        Journal = self.env["account.journal"]
        self.sale_journals = Journal.search(
            [("type", "=", "sale"), ("company_id", "=", self.company.id)]
        )

        self.AccountMove = self.env["account.move"]
        self.ProductProduct = self.env["product.product"]
        self.ResPartner = self.env["res.partner"]
        self.AccountTax = self.env["account.tax"]

        self.productA = self.ProductProduct.create(
            {"name": "Product A", "list_price": "2.0"}
        )
        self.productB = self.ProductProduct.create(
            {"name": "Product B", "list_price": "3.0"}
        )

        self.pt_country = self.env.ref("base.pt")
        self.partnerA = self.ResPartner.create(
            {
                "name": "Customer A",
                "country_id": self.pt_country.id,
                "city": "Porto",
                "zip": "2000-555",
                "vat": "PT501442510",
            }
        )

    @patch("requests.request", side_effect=mock_request_side_effect)
    def test_test_mode_without_credentials_blocks_invoice_issuance(self, mock_request):
        """Test mode never sends an invoice using production credentials."""
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        self.provider.mode = "test"

        with self.assertRaisesRegex(UserError, "test account name and API key"):
            invoice.action_post()

        mock_request.assert_not_called()

    @patch("requests.request")
    def test_first_invoice_records_the_connected_account(self, mock_request):
        """The invoice keeps the account used for remote issuance."""
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        account_name = self.provider.invoicexpress_account_name.lower()
        mock_request.side_effect = mock_request_side_effect
        invoice.action_post()
        self._get_sent_payload(mock_request, "invoices.json")
        document = invoice.l10n_pt_fiscal_document_ids
        self.assertEqual(document.provider, "invoicexpress")
        self.assertEqual(document.provider_account, account_name)
        self.assertEqual(document.company_id, invoice.company_id)

    @patch("requests.request", side_effect=mock_request_side_effect)
    def test_test_mode_uses_only_test_credentials(self, mock_request):
        """An ordinary database can issue against a sandbox in Test mode."""
        self.provider.write(
            {
                "mode": "test",
                "invoicexpress_test_account_name": "sandbox",
                "invoicexpress_test_api_key": "SANDBOX-KEY",
            }
        )
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        invoice.action_post()
        self.assertEqual(
            invoice.l10n_pt_fiscal_document_ids.provider_account, "sandbox"
        )
        self.assertTrue(mock_request.call_args_list)
        for call in mock_request.call_args_list:
            self.assertTrue(
                call.args[1].startswith("https://sandbox.app.invoicexpress.com/")
            )
            self.assertEqual(call.kwargs["params"]["api_key"], "SANDBOX-KEY")

    @patch("requests.request")
    def test_workflow_post_and_cancel_invoice(self, mock_request):
        """Posting and cancelling an invoice also cancels it on InvoiceXpress."""
        mock_request.side_effect = mock_request_side_effect
        invoice = self._make_invoice_with_taxes(self._make_invoice_tax("IVA23", 23))
        reason = "Emitida por engano"
        self._check_invoice_workflow(invoice, self.provider, "FR", reason=reason)

        changes = [
            (index, call)
            for index, call in enumerate(mock_request.call_args_list)
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(changes), 2)
        _, cancel_call = changes[1]
        self.assertIn(
            f"/invoice_receipts/{invoice.l10n_pt_doc_id}/", cancel_call.args[1]
        )
        self.assertEqual(
            json.loads(cancel_call.kwargs["data"]),
            {"invoice": {"state": "canceled", "message": reason}},
        )
        # The annulled PDF is fetched on demand, not during cancellation.
        # The post-finalize window still holds the automatic-policy
        # issuance poll, so scope the check to after the annulment PUT.
        self.assertFalse(
            any(
                "api/pdf" in call.args[1]
                for call in mock_request.call_args_list[changes[1][0] + 1 :]
            )
        )

    @patch("requests.request")
    def test_workflow_pay_invoice_and_cancel_receipt(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        self._check_receipt_workflow(invoice, self.provider)

    def test_res_partner__prepare_invoicexpress_vals(self):
        partner_PT = self.partnerA.copy({"country_id": self.env.ref("base.pt").id})
        partner_PT_vals = partner_PT._prepare_invoicexpress_vals()
        self.assertEqual(
            partner_PT_vals["language"], "pt", "Address in Portugal uses pt language"
        )
        partner_ES = self.partnerA.copy({"country_id": self.env.ref("base.es").id})
        partner_ES_vals = partner_ES._prepare_invoicexpress_vals()
        self.assertEqual(
            partner_ES_vals["language"], "es", "Address in Spain uses es language"
        )
        partner_FR = self.partnerA.copy({"country_id": self.env.ref("base.fr").id})
        partner_FR_vals = partner_FR._prepare_invoicexpress_vals()
        self.assertEqual(
            partner_FR_vals["language"],
            "en",
            "Address not in Spain or Portugal uses en language",
        )

    def test_010_get_config_and_base_url(self):
        API = self.provider
        url = API._build_url(API._get_config(self.sale_journals[0]), "dummy.json")
        self.assertEqual(url, "https://ACCOUNT.app.invoicexpress.com/dummy.json")

    @patch.object(requests, "request")
    def test_100_create_invoicexpress_tax(self, mock_request):
        mock_request.return_value = mock_response(
            {
                "tax": {
                    "id": 12345,
                    "name": "IVA23",
                    "value": 23.0,
                    "region": "PT",
                    "default_tax": 1,
                }
            }
        )
        taxA = self._make_invoice_tax("IVA23", 23)
        taxA.action_invoicexpress_tax_create(journal=self.sale_journals[0])
        self.assertEqual(taxA.invoicexpress_id, "12345")

    @patch("requests.request")
    def test_101_create_invoicexpress_invoice(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, tax)
        self.provider.write(
            {
                "invoicexpress_account_name": "SALES",
                "invoicexpress_api_key": "SALES-KEY",
            }
        )
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FR")
        self.assertEqual(invoice.l10n_pt_doc_id, str(10000000 + invoice.id))
        self.assertEqual(invoice.name, "FR MYSEQ/123")
        self.assertNotIn("tax_exemption", self._get_sent_invoice(mock_request))
        self.assertTrue(mock_request.call_args_list)
        for call in mock_request.call_args_list:
            self.assertTrue(
                call.args[1].startswith("https://SALES.app.invoicexpress.com/"),
                call.args[1],
            )
            self.assertEqual(call.kwargs["params"]["api_key"], "SALES-KEY")

    @patch("requests.request")
    def test_html_narration_reaches_the_provider_as_plain_text(self, mock_request):
        """The provider's notes field is plain text: an invoice whose
        observations carry HTML — terms formatting, the transport
        mentions — sends readable text with line breaks, never tags."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, tax)
        invoice.narration = (
            "<p>Local de Carga: Rua &amp; Filhos</p><p>Segunda linha</p>"
        )

        invoice.action_post()

        observations = self._get_sent_invoice(mock_request)["observations"]
        self.assertNotIn("<p>", observations)
        self.assertIn("Local de Carga: Rua & Filhos", observations)
        self.assertIn("\n", observations)
        self.assertIn("Segunda linha", observations)

    @patch("requests.request")
    def test_series_sync_mirrors_registered_categories_per_document_type(
        self, mock_request
    ):
        """The accountant maintains series in the InvoiceXpress
        backoffice: the 2026 série is AT-registered for invoices and
        credit notes but only ATCUD-relevant (N/D) for transport, and
        the 2025 série is registered for invoices only. Syncing mirrors
        each registered category as its own typed series row —
        2026 (FT), 2026 (NC), 2025 (FT) — the unregistered transport
        category gets no row, and a repeated sync refreshes the same
        rows instead of duplicating them."""
        mock_request.side_effect = mock_request_side_effect

        written = self.provider._sync_document_series()

        series = self.env["l10n_pt.fiscal.series"].search(
            [("provider_id", "=", self.provider.id)]
        )
        self.assertEqual(len(series), 5)
        self.assertEqual(written, 5)
        by_name = {row.name: row for row in series}
        self.assertEqual(
            sorted(by_name),
            ["2025 (FT)", "2026 (FR)", "2026 (FT)", "2026 (NC)", "2026 (RG)"],
        )
        ft2026 = by_name["2026 (FT)"]
        self.assertEqual(ft2026.doc_type, "FT")
        self.assertEqual(ft2026.code, "2026")
        # The mirror key is the stable collection + document type —
        # the live category sequence id moves when the remote sequence
        # renews and so cannot be the key.
        self.assertEqual(ft2026.remote_code, "146090:FT")
        self.assertEqual(ft2026.company_id, self.company)
        self.assertEqual(ft2026.metadata["sequence_id"], 146090)
        self.assertEqual(ft2026.metadata["validation_code"], "FTAB1234")
        self.assertTrue(ft2026.metadata["default_sequence"])
        self.assertEqual(by_name["2026 (NC)"].doc_type, "NC")
        self.assertEqual(by_name["2025 (FT)"].remote_code, "146080:FT")

        # Syncing again refreshes the same five rows — nothing new.
        self.provider._sync_document_series()
        self.assertEqual(
            len(
                self.env["l10n_pt.fiscal.series"].search(
                    [("provider_id", "=", self.provider.id)]
                )
            ),
            5,
        )

    @patch("requests.request")
    def test_series_sync_deactivates_lost_categories_and_recovers_them(
        self, mock_request
    ):
        """The 2025 série stops being registered for invoices in the
        backoffice — the next sync deactivates its mirror row rather
        than deleting it, so documents already linked keep their
        meaning. When the série is registered again the following sync
        reactivates the row automatically. But a series the accountant
        deactivated by hand stays inactive across syncs — the operator's
        choice is not overridden."""
        mock_request.side_effect = mock_request_side_effect
        self.provider._sync_document_series()
        row_2025 = self.env["l10n_pt.fiscal.series"].search(
            [("provider_id", "=", self.provider.id), ("remote_code", "=", "146080:FT")]
        )
        row_nc = self.env["l10n_pt.fiscal.series"].search(
            [("provider_id", "=", self.provider.id), ("remote_code", "=", "146090:NC")]
        )
        self.assertTrue(row_2025.active)

        # The accountant retires 2026 (NC) by hand — a local choice.
        row_nc.active = False
        # The backoffice loses the 2025 invoice registration.
        for seq in invoicexpress_mock._SEQUENCES:
            if seq["serie"] == "2025":
                seq["current_invoice_validation_code"] = "N/D"

        self.provider._sync_document_series()

        rows = (
            self.env["l10n_pt.fiscal.series"]
            .with_context(active_test=False)
            .search([("provider_id", "=", self.provider.id)])
        )
        # Deactivated, not deleted: the mirror still knows the série.
        self.assertEqual(len(rows), 5)
        self.assertFalse(row_2025.active)
        self.assertTrue((row_2025.metadata or {}).get("sync_deactivated"))
        # The hand-deactivated row is untouched by the sweep.
        self.assertFalse(row_nc.active)

        # The backoffice registers 2025 for invoices again.
        for seq in invoicexpress_mock._SEQUENCES:
            if seq["serie"] == "2025":
                seq["current_invoice_validation_code"] = "FTNE2025"

        self.provider._sync_document_series()

        # The sync-deactivated row recovers automatically...
        self.assertTrue(row_2025.active)
        self.assertEqual(row_2025.metadata["validation_code"], "FTNE2025")
        # ...while the operator's manual choice still stands.
        self.assertFalse(row_nc.active)

    def _sync_mock_series(self, mock_request):
        """Mock the API and synchronize the seeded series."""
        mock_request.side_effect = mock_request_side_effect
        self.provider._sync_document_series()

    def _get_series(self, remote_code):
        return self.env["l10n_pt.fiscal.series"].search(
            [("provider_id", "=", self.provider.id), ("remote_code", "=", remote_code)]
        )

    @patch("requests.request")
    def test_journal_family_uses_configured_invoice_type(self, mock_request):
        """The journal is pinned to the 2026 series family and configured
        for invoice-receipts: posting issues an FR numbered on that
        family's FR sequence — the family decides where to number, the
        configured document type decides which document."""
        tax = self._make_invoice_tax("IVA23", 23)
        self._sync_mock_series(mock_request)
        invoice = self._make_invoice_with_taxes(tax, doc_type="invoice_receipt")
        invoice.journal_id.l10n_pt_doc_series_family_id = self._get_series(
            "146090:FT"
        ).family_id

        invoice.action_post()

        self.assertEqual(invoice.l10n_pt_doc_type, "FR")
        self.assertEqual(invoice.l10n_pt_doc_series_id, self._get_series("146090:FR"))
        payload = self._get_sent_payload(mock_request, "invoice_receipts.json")
        self.assertEqual(payload.get("sequence_id"), 146097)

    @patch("requests.request")
    def test_credit_note_follows_issued_invoice_family_after_journal_changes(
        self, mock_request
    ):
        """The invoice issued on the 2026 family; the journal family is
        then switched to 2025. Its credit note still numbers on the
        original invoice's family — the 2026 NC sequence — never on
        the journal's new family."""
        tax = self._make_invoice_tax("IVA23", 23)
        self._sync_mock_series(mock_request)
        invoice = self._make_ft_invoice(tax)
        invoice.journal_id.l10n_pt_doc_series_family_id = self._get_series(
            "146090:FT"
        ).family_id
        invoice.action_post()

        invoice.journal_id.l10n_pt_doc_series_family_id = self._get_series(
            "146080:FT"
        ).family_id
        mock_request.reset_mock()

        credit = invoice._reverse_moves()
        self.assertEqual(credit.state, "draft")
        credit.action_post()

        self.assertEqual(credit.l10n_pt_doc_series_id, self._get_series("146090:NC"))
        payload = self._get_sent_payload(mock_request, "credit_notes.json")
        self.assertEqual(payload.get("sequence_id"), 146095)

    @patch("requests.request")
    def test_credit_note_blocks_without_active_original_family_sequence(
        self, mock_request
    ):
        """Same family switch, but the 2026 family's credit-note series
        was archived locally. The reversal cannot fall back to the
        journal's new family or the provider default: posting blocks
        naming the missing series and no remote credit note exists."""
        tax = self._make_invoice_tax("IVA23", 23)
        self._sync_mock_series(mock_request)
        invoice = self._make_ft_invoice(tax)
        invoice.journal_id.l10n_pt_doc_series_family_id = self._get_series(
            "146090:FT"
        ).family_id
        invoice.action_post()

        invoice.journal_id.l10n_pt_doc_series_family_id = self._get_series(
            "146080:FT"
        ).family_id
        self._get_series("146090:NC").active = False
        mock_request.reset_mock()

        credit = invoice._reverse_moves()
        with (
            self.assertRaisesRegex(UserError, "2026.*NC"),
            self.env.cr.savepoint(),
        ):
            credit.action_post()

        credit.invalidate_recordset()
        self.assertEqual(credit.state, "draft")
        posts = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and "credit_notes.json" in call.args[1]
        ]
        self.assertFalse(posts)

    @patch("requests.request")
    def test_credit_note_refuses_original_on_a_different_account(self, mock_request):
        """A credit note referencing an InvoiceXpress-issued invoice must
        post on the account that issued the original: switching the
        connected account first refuses the posting before any remote
        request, and restoring the original account lets the same
        reversal through carrying the owner reference."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()

        credit = invoice._reverse_moves()
        self.assertEqual(credit.state, "draft")
        account_name = self.provider.invoicexpress_account_name
        self.provider.invoicexpress_account_name = "different"
        mock_request.reset_mock()

        with (
            self.assertRaisesRegex(UserError, "Configure the original account"),
            self.env.cr.savepoint(),
        ):
            credit.action_post()
        mock_request.assert_not_called()
        credit.invalidate_recordset()
        self.assertEqual(credit.state, "draft")
        self.assertFalse(credit.l10n_pt_doc_id)

        self.provider.invoicexpress_account_name = account_name
        credit.action_post()

        payload = self._get_sent_payload(mock_request, "credit_notes.json")
        self.assertEqual(payload.get("owner_invoice_id"), invoice.l10n_pt_doc_id)

    @patch("requests.request")
    def test_fr_series_pick_turns_the_invoice_into_an_invoice_receipt(
        self, mock_request
    ):
        """The sales journal is configured for plain invoices, but the
        customer pays at issuance: the operator picks the 2026 (FR)
        series on the draft. The document becomes an invoice-receipt —
        posting issues it on the invoice-receipts endpoint, numbered
        on the picked series' FR sequence."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, doc_type="invoice")
        self._sync_mock_series(mock_request)
        fr_series = self._get_series("146090:FR")
        self.assertTrue(fr_series)

        invoice.l10n_pt_doc_series_id = fr_series

        self.assertEqual(invoice.l10n_pt_doc_type, "FR")
        invoice.action_post()
        payload = self._get_sent_payload(mock_request, "invoice_receipts.json")
        self.assertEqual(payload.get("sequence_id"), 146097)

    @patch("requests.request")
    def test_invoice_without_series_uses_the_provider_default(self, mock_request):
        """Series are optional: the operator invoices without picking
        one and the document issues on the InvoiceXpress account
        default — the payload carries no series at all."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, doc_type="invoice")
        self.assertFalse(invoice.l10n_pt_doc_series_id)

        invoice.action_post()

        self.assertTrue(invoice.l10n_pt_doc_id)
        payload = self._get_sent_payload(mock_request, "invoices.json")
        self.assertNotIn("sequence_id", payload)

    @patch("requests.request")
    def test_series_pick_sends_the_live_category_sequence_id(self, mock_request):
        """The 2026 série renews remotely — its invoice sequence id
        changes after the Odoo sync. The operator still picks the
        mirrored 2026 (FT): issuance revalidates the série live and
        numbers on the renewed sequence, not the stale mirrored id."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, doc_type="invoice")
        self._sync_mock_series(mock_request)
        invoice.l10n_pt_doc_series_id = self._get_series("146090:FT")
        # The backoffice renews the sequence: new id, same série.
        for seq in invoicexpress_mock._SEQUENCES:
            if seq["id"] == 146090:
                seq["current_invoice_sequence_id"] = 146199

        mock_request.reset_mock()
        invoice.action_post()

        payload = self._get_sent_payload(mock_request, "invoices.json")
        self.assertEqual(payload.get("sequence_id"), 146199)
        series_lookups = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "GET" and "sequences/146090.json" in call.args[1]
        ]
        self.assertEqual(len(series_lookups), 1)

    @patch("requests.request")
    def test_ineligible_series_blocks_issuance_before_any_remote_document(
        self, mock_request
    ):
        """The backoffice voids the AT registration of the picked
        series after the operator's pick. Posting must fail naming the
        series — and no remote document may be created: a silent fall
        back to the account default would certify the wrong series."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, doc_type="invoice")
        self._sync_mock_series(mock_request)
        invoice.l10n_pt_doc_series_id = self._get_series("146090:FT")
        for seq in invoicexpress_mock._SEQUENCES:
            if seq["id"] == 146090:
                seq["current_invoice_validation_code"] = "N/D"

        with self.assertRaises(UserError):
            invoice.action_post()

        posts = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and "invoices.json" in call.args[1]
        ]
        self.assertFalse(posts)
        self.assertFalse(invoice.l10n_pt_doc_id)

    @patch("requests.request")
    def test_clearing_the_series_pick_falls_back_to_the_journal_type(
        self, mock_request
    ):
        """On a simplified-invoice journal the operator picks the
        2026 (FT) series for one customer invoice — the document
        becomes an FT. Changing their mind and clearing the pick
        returns the draft to the journal's simplified-invoice type."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, doc_type="simplified_invoice")
        self._sync_mock_series(mock_request)
        self.assertEqual(invoice.l10n_pt_doc_type, "FS")

        invoice.l10n_pt_doc_series_id = self._get_series("146090:FT")
        self.assertEqual(invoice.l10n_pt_doc_type, "FT")

        invoice.l10n_pt_doc_series_id = False
        self.assertEqual(invoice.l10n_pt_doc_type, "FS")

    @patch("requests.request")
    def test_series_type_mismatch_blocks_issuance(self, mock_request):
        """A credit note must never number on an invoice series. Data
        drift mislabels the mirrored NC row as FT after the pick; at
        issuance the provider repeats the type check and refuses."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, doc_type="invoice")
        self._sync_mock_series(mock_request)
        invoice.action_post()
        credit = invoice._reverse_moves()
        nc_series = self._get_series("146090:NC")
        credit.l10n_pt_doc_series_id = nc_series
        # Data drift: the mirror row no longer matches the document.
        nc_series.doc_type = "FT"

        with self.assertRaises(UserError):
            credit.action_post()

        posts = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and "credit_notes.json" in call.args[1]
        ]
        self.assertFalse(posts)

    def _get_sent_receipts(self, mock_request):
        return [
            json.loads(call.kwargs["data"])["partial_payment"]
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and "partial_payments.json" in call.args[1]
        ]

    @patch("requests.request")
    def test_receipt_follows_the_liquidated_invoices_series_family(self, mock_request):
        """The customer invoice was issued on the 2026 (FT) series.
        Paying it issues the receipt on the same series family — the
        provider is told to number it on the 2026 série, whose
        registered RG sequence belongs to that family."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        self._sync_mock_series(mock_request)
        invoice.l10n_pt_doc_series_id = self._get_series("146090:FT")
        invoice.action_post()

        self._pay(invoice)

        receipts = self._get_sent_receipts(mock_request)
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].get("serie"), "2026")

    @patch("requests.request")
    def test_receipt_for_seriesless_invoice_omits_the_series(self, mock_request):
        """The invoice was issued on the InvoiceXpress account default
        — no series pick. Its receipt carries no series either, and
        the provider applies its normal default behavior."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        mock_request.side_effect = mock_request_side_effect
        invoice.action_post()

        self._pay(invoice)

        receipts = self._get_sent_receipts(mock_request)
        self.assertEqual(len(receipts), 1)
        self.assertNotIn("serie", receipts[0])

    @patch("requests.request")
    def test_receipt_fails_when_the_series_family_has_no_registered_rg(
        self, mock_request
    ):
        """The invoice was issued on the 2025 (FT) series — a série
        whose collection is only registered for invoices, never for
        receipts. Paying it must fail rather than receipt on an
        unrelated series: the customer document would otherwise
        misstate the payment's fiscal series."""
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        self._sync_mock_series(mock_request)
        invoice.l10n_pt_doc_series_id = self._get_series("146080:FT")
        invoice.action_post()

        with self.assertRaises(UserError):
            self._pay(invoice)

        self.assertFalse(self._get_sent_receipts(mock_request))

    @patch("requests.request")
    def test_payment_across_series_families_receipts_each_on_its_own(
        self, mock_request
    ):
        """The backoffice registers the 2025 série for receipts too,
        and the operator syncs. One payment now settles two invoices
        issued on different series families — receipts are per-invoice,
        each numbered on its own invoice's family: the first on 2026,
        the second on 2025."""
        for seq in invoicexpress_mock._SEQUENCES:
            if seq["serie"] == "2025":
                seq["current_receipt_sequence_id"] = 146088
                seq["current_receipt_validation_code"] = "RG2025AB"
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        self._sync_mock_series(mock_request)
        invoice1.l10n_pt_doc_series_id = self._get_series("146090:FT")
        invoice2.l10n_pt_doc_series_id = self._get_series("146080:FT")
        (invoice1 | invoice2).action_post()

        self._pay(invoice1 | invoice2, group=True)

        receipts = self._get_sent_receipts(mock_request)
        self.assertEqual(len(receipts), 2)
        self.assertEqual(sorted(r.get("serie") for r in receipts), ["2025", "2026"])

    @patch("requests.request")
    def test_invoice_without_invoice_date_still_issues(self, mock_request):
        """Confirming without an invoice date issues with the effective dates."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, invoice_date=False)
        invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        payload = self._get_sent_invoice(mock_request)
        self.assertEqual(payload["date"], invoice.invoice_date.strftime("%d/%m/%Y"))
        self.assertEqual(
            payload["due_date"], invoice.invoice_date_due.strftime("%d/%m/%Y")
        )

    @patch("requests.request")
    def test_pdf_download_waits_for_print_action(self, mock_request):
        """With the manual invoice PDF policy, posting issues the
        document without fetching its PDF; printing fetches it."""
        mock_request.side_effect = mock_request_side_effect
        provider = self.provider
        provider.invoice_policy = "manual"
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        self.assertFalse(invoice.invoice_pdf_report_id)

        def pdf_calls():
            return [
                call
                for call in mock_request.call_args_list
                if "api/pdf" in call.args[1]
            ]

        self.assertFalse(pdf_calls())
        invoice.action_print_pdf()
        self.assertTrue(pdf_calls())

    @patch("requests.request")
    def test_pdf_fetch_survives_provider_row_migration(self, mock_request):
        """A pre-migration document keeps pointing at the legacy shared
        provider row after the company links its own account row:
        printing still retrieves the certified PDF, because the account
        is resolved through the company, never guessed from the row."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        # The migration does not re-point documents: simulate the
        # divergent state by moving the document to a legacy row.
        legacy = self.env["l10n_pt.fiscal.provider"].create(
            {"name": "Legacy InvoiceXpress", "code": "invoicexpress"}
        )
        invoice.l10n_pt_doc_provider_id = legacy
        invoice.invoice_pdf_report_file = False

        with self._download_pdf():
            invoice.action_print_pdf()

        document = self.env["l10n_pt.fiscal.document"].search(
            [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)],
            limit=1,
        )
        self.assertTrue(invoice.invoice_pdf_report_id)
        self.assertEqual(document.pdf_attachment_id, invoice.invoice_pdf_report_id)

    @patch("requests.request")
    def test_rate_limited_invoice_creation_is_not_replayed(self, mock_request):
        """A rate-limited fiscal write is surfaced, not repeated automatically."""
        attempts = []

        def respond(method, url, **kwargs):
            if method == "POST" and url.endswith("/invoices.json"):
                attempts.append(url)
                return mock_response(
                    {"errors": [{"error": "Rate Limit Exceeded"}]}, status_code=429
                )
            return mock_request_side_effect(method, url, **kwargs)

        mock_request.side_effect = respond
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        with self.assertRaisesRegex(UserError, "Rate Limit Exceeded"):
            invoice.action_post()
        self.assertEqual(len(attempts), 1)

    @patch("requests.request")
    def test_api_array_error_surfaces_the_provider_message(self, mock_request):
        """InvoiceXpress answers some failures with a bare array of error
        objects instead of the usual envelope — the receipts endpoint
        does this. The user must read the provider's message, not a
        server error."""

        def side_effect(method, url, **kwargs):
            if method == "POST" and "invoice_receipts" in url:
                return mock_response(
                    [{"error": "Sequence is invalid"}], status_code=422
                )
            return mock_request_side_effect(method, url, **kwargs)

        mock_request.side_effect = side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)

        with self.assertRaises(UserError) as raised:
            invoice.action_post()

        self.assertIn("Sequence is invalid", str(raised.exception))

    def test_issuance_policies_configured_in_settings(self):
        """The accountant opens Invoicing settings to slow down receipt
        issuance to manual: the Document Issuance dropdowns edit the provider
        account record serving her company, and what is set there is what
        the next settings visit shows."""
        provider = self.provider
        self.assertEqual(provider.receipt_policy, "automatic")

        settings = self.env["res.config.settings"].create(
            {"invoicexpress_receipt_policy": "manual"}
        )
        settings.execute()

        self.assertEqual(provider.receipt_policy, "manual")
        # Untouched policies keep their values rather than being blanked.
        self.assertEqual(provider.invoice_policy, "automatic")
        reloaded = self.env["res.config.settings"].create({})
        self.assertEqual(reloaded.invoicexpress_receipt_policy, "manual")

    @patch("requests.request")
    def test_automatic_pdf_policy_fetches_at_posting(self, mock_request):
        """With the default automatic policy, posting polls the provider
        PDF right after issuance and stores the certified copy."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            invoice.action_post()
        self.assertTrue(invoice.l10n_pt_doc_id)
        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf" in call.args[1]
        ]
        self.assertTrue(pdf_calls)
        self.assertTrue(invoice.invoice_pdf_report_id)

    @patch("requests.request")
    def test_same_exemption_sent_at_document_level(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax_a = self._make_invoice_tax("Exempt A", 0, reason="M07")
        tax_b = self._make_invoice_tax("Exempt B", 0, reason="M07")
        taxable = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax_a, tax_b, taxable)
        self.assertEqual(invoice.invoicexpress_tax_exemption, "M07")
        invoice.action_post()
        payload = self._get_sent_invoice(mock_request)
        self.assertEqual(payload["tax_exemption"], "M07")
        self.assertEqual(len(payload["items"]), 3)

    @patch("requests.request")
    def test_text_lines_issue_as_zero_price_items(self, mock_request):
        """Sections and notes reach InvoiceXpress as zero-price items."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "display_type": "line_section",
                            "name": "Adiantamentos",
                        }
                    ),
                    Command.create(
                        {
                            "display_type": "line_note",
                            # Line names are HTML: entities and markup
                            # must not leak into the API payload.
                            "name": (
                                "<p>Advance payment of 157.44&nbsp;€ "
                                "already <b>invoiced</b></p>"
                            ),
                        }
                    ),
                ]
            }
        )
        lines = invoice.invoice_line_ids
        lines.filtered(lambda line: line.display_type == "line_section").sequence = 1
        lines.filtered(lambda line: line.display_type == "product").sequence = 2
        lines.filtered(lambda line: line.display_type == "line_note").sequence = 3
        invoice.action_post()
        items = self._get_sent_invoice(mock_request)["items"]
        self.assertEqual(len(items), 3)
        section_item, product_item, note_item = items
        for item in (section_item, note_item):
            self.assertEqual(item["name"], "Text")
            self.assertEqual(item["unit_price"], 0)
            self.assertEqual(item["quantity"], 1)
            self.assertEqual(item["tax"], {"name": "IVA23", "value": 23})
        self.assertEqual(section_item["description"], "Adiantamentos")
        self.assertEqual(
            note_item["description"], "Advance payment of 157.44 € already invoiced"
        )
        self.assertEqual(product_item["unit_price"], 2.0)

    @patch("requests.request")
    def test_manual_currency_rate_is_sent(self, mock_request):
        """A manually overridden invoice rate reaches the payload."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        journal = self.sale_journals[0]
        provider = self.provider
        journal.write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "invoicexpress_doc_type": "invoice_receipt",
            }
        )
        usd = self.env.ref("base.USD")
        # The foreign-currency premise needs a non-USD company; test
        # databases default the main company to USD.
        self.company.currency_id = self.env.ref("base.EUR")
        invoice = self.AccountMove.create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partnerA.id,
                "journal_id": journal.id,
                "invoice_date": fields.Date.today(),
                "currency_id": usd.id,
                "invoice_currency_rate": 2.0,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.productA.id,
                            "name": "Product A",
                            "quantity": 1,
                            "price_unit": 2.0,
                            "tax_ids": [Command.set([tax.id])],
                        }
                    )
                ],
            }
        )
        invoice.action_post()
        payload = self._get_sent_invoice(mock_request)
        self.assertEqual(payload["currency_code"], "USD")
        self.assertEqual(payload["rate"], "2.0")
        product_line = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )[:1]
        self.assertEqual(
            payload["items"][0]["unit_price"],
            product_line.price_unit / 2.0,
        )

    @patch("requests.request")
    def test_mixed_exemptions_block_before_provider_request(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax_a = self._make_invoice_tax("Exempt A", 0, reason="M07")
        tax_b = self._make_invoice_tax("Exempt B", 0, reason="M16")
        taxable = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax_a, tax_b, taxable)
        with self.assertRaisesRegex(UserError, "M07, M16"):
            invoice.action_post()
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_invoice_rejects_negative_lines_before_http(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax, tax)
        lines = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        lines[0].price_unit = 10
        second_line = lines[1]
        for negative in (
            {"price_unit": -1, "quantity": 1},
            {"price_unit": 1, "quantity": -1},
        ):
            with self.subTest(negative=negative):
                second_line.write(negative)
                self.assertGreater(invoice.amount_total, 0)
                with (
                    self.assertRaisesRegex(
                        UserError,
                        "InvoiceXpress does not accept a negative unit price "
                        "or quantity",
                    ),
                    self.env.cr.savepoint(),
                ):
                    invoice.action_post()
                self.assertEqual(invoice.state, "draft")
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_debit_note_links_invoicexpress_original(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        origin = self._make_invoice_with_taxes(tax)
        origin.action_post()
        origin_doc_id = origin.l10n_pt_doc_id
        mock_request.reset_mock()

        wizard = (
            self.env["account.debit.note"]
            .with_context(active_model="account.move", active_ids=origin.ids)
            .create({"copy_lines": True, "reason": "Adjustment"})
        )
        action = wizard.create_debit()
        debit = self.env["account.move"].browse(action["res_id"])
        debit.action_post()

        self.assertEqual(debit.l10n_pt_doc_type, "ND")
        self.assertEqual(debit.l10n_pt_doc_id, str(10000000 + debit.id))
        self.assertEqual(debit.name, "ND MYSEQ/456")
        create_call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/debit_notes.json")
        )
        data = json.loads(create_call.kwargs["data"])
        self.assertEqual(data["invoice"]["owner_invoice_id"], origin_doc_id)
        self.assertNotIn("raw_owner_invoice", data["invoice"])
        self.assertNotIn("raw_owner_invoice", data)
        finalize_call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and f"/debit_notes/{debit.l10n_pt_doc_id}/change-state.json" in call.args[1]
        )
        self.assertEqual(
            json.loads(finalize_call.kwargs["data"]),
            {"invoice": {"state": "finalized"}},
        )

    @patch("requests.request")
    def test_debit_note_requires_verified_original_account(self, mock_request):
        """A debit note linked to an invoice issued before account
        tracking is refused until the original's issuing account is
        verified on its fiscal record; once verified, the debit note
        posts and still references the same remote original."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        origin = self._make_invoice_with_taxes(tax)
        origin.action_post()
        origin_doc_id = origin.l10n_pt_doc_id
        row = origin.l10n_pt_fiscal_document_ids
        self._set_fixture_issuing_account(row, "-")
        origin.invoicexpress_issued_account = False

        wizard = (
            self.env["account.debit.note"]
            .with_context(active_model="account.move", active_ids=origin.ids)
            .create({"copy_lines": True, "reason": "Adjustment"})
        )
        action = wizard.create_debit()
        debit = self.env["account.move"].browse(action["res_id"])
        mock_request.reset_mock()

        with (
            self.assertRaisesRegex(
                UserError, "Verify the issuing InvoiceXpress account"
            ),
            self.env.cr.savepoint(),
        ):
            debit.action_post()
        mock_request.assert_not_called()
        debit.invalidate_recordset()
        self.assertEqual(debit.state, "draft")
        self.assertFalse(debit.l10n_pt_doc_id)

        row.action_invoicexpress_verify_issuing_account()
        mock_request.reset_mock()
        debit.action_post()

        create_call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/debit_notes.json")
        )
        data = json.loads(create_call.kwargs["data"])
        self.assertEqual(data["invoice"]["owner_invoice_id"], origin_doc_id)

    @patch("requests.request")
    def test_debit_note_external_original_uses_raw_reference(self, mock_request):
        mock_request.side_effect = mock_request_side_effect
        move_form = Form(self.AccountMove.with_context(default_move_type="out_invoice"))
        move_form.invoice_date = fields.Date.today()
        move_form.partner_id = self.partnerA
        tax = self._make_invoice_tax("IVA23", 23)
        with move_form.invoice_line_ids.new() as line:
            line.product_id = self.productA
            line.tax_ids.clear()
            line.tax_ids.add(tax)
        origin = move_form.save()
        # Databases with real configuration may already carry a provider
        # on the default sale journal; strip it so the origin stays an
        # external (non-InvoiceXpress) document.
        origin.journal_id.l10n_pt_doc_provider_id = False
        origin.l10n_pt_doc_provider_id = False
        origin.action_post()
        origin_name = origin.name
        self.assertFalse(origin.l10n_pt_doc_id)

        journal = origin.journal_id
        journal.write(
            {
                "l10n_pt_doc_provider_id": self.provider.id,
                "invoicexpress_doc_type": "invoice_receipt",
            }
        )
        mock_request.reset_mock()
        wizard = (
            self.env["account.debit.note"]
            .with_context(active_model="account.move", active_ids=origin.ids)
            .create(
                {
                    "copy_lines": True,
                    "reason": "Adjustment",
                    "journal_id": journal.id,
                }
            )
        )
        action = wizard.create_debit()
        debit = self.env["account.move"].browse(action["res_id"])
        debit.action_post()

        self.assertEqual(debit.l10n_pt_doc_type, "ND")
        create_call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/debit_notes.json")
        )
        data = json.loads(create_call.kwargs["data"])
        self.assertEqual(data["invoice"]["raw_owner_invoice"], origin_name)
        self.assertNotEqual(data["invoice"]["raw_owner_invoice"], debit.ref)
        self.assertNotIn("owner_invoice_id", data["invoice"])

    @patch("requests.request")
    def test_invoice_settles_on_payment(self, mock_request):
        """A fully paid FT invoice is not settled through a state change:
        settlement belongs to the RG receipts liquidating its payments."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FT")

        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"amount": invoice.amount_total})
        )
        wizard.action_create_payments()

        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "paid")
        settle_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and "change-state.json" in call.args[1]
            and json.loads(call.kwargs["data"]).get("invoice", {}).get("state")
            == "settled"
        ]
        self.assertFalse(settle_calls)
        # The money received is liquidated by the receipt instead.
        self.assertTrue(self._receipt_calls(mock_request))

    @patch("requests.request")
    def test_cancel_document_refuses_a_different_invoicexpress_account(
        self, mock_request
    ):
        """A registry row issued under a different InvoiceXpress account
        refuses to cancel remotely; restoring the issuing account — even
        with rotated credentials — lets the annulment through."""
        mock_request.side_effect = mock_request_side_effect
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        invoice.action_post()
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)]
            )
        )
        self.assertEqual(document.provider_account, "account")
        self.provider.invoicexpress_account_name = "DIFFERENT"
        mock_request.reset_mock()

        with self.assertRaisesRegex(UserError, "Configure the original account"):
            document.action_cancel_document()
        mock_request.assert_not_called()
        self.assertEqual(document.state, "done")

        self.provider.write(
            {
                "invoicexpress_account_name": "ACCOUNT",
                "invoicexpress_api_key": "ROTATED",
            }
        )
        document.action_cancel_document()
        self.assertEqual(document.state, "cancel")

    @patch("requests.request")
    def test_legacy_invoice_requires_verification_before_cancelling(self, mock_request):
        """A document issued before account tracking refuses to cancel
        until its account is verified: a remote read returning a
        different legal number cannot vouch for it, while a match
        stamps the account and lets the annulment through."""
        mock_request.side_effect = mock_request_side_effect
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        invoice.action_post()
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)]
            )
        )
        # A genuinely old issue carries no account evidence anywhere.
        self._set_fixture_issuing_account(document, "-")
        invoice.invoicexpress_issued_account = False
        remote_id = document.doc_remote_id
        doc_name = document.name
        mock_request.reset_mock()

        with self.assertRaisesRegex(
            UserError, "Verify the issuing InvoiceXpress account"
        ):
            document.action_cancel_document()
        mock_request.assert_not_called()
        self.assertEqual(document.state, "done")

        # A remote document numbered differently cannot vouch for the
        # issuing account.
        mock_request.side_effect = None
        mock_request.return_value = mock_response(
            {
                "invoice": {
                    "id": int(remote_id),
                    "inverted_sequence_number": "OTHER/1",
                    "status": "final",
                }
            }
        )
        with self.assertRaisesRegex(UserError, "does not match"):
            document.action_invoicexpress_verify_issuing_account()
        mock_request.assert_called_once()
        self.assertEqual(mock_request.call_args[0][0], "GET")
        self.assertEqual(document.provider_account, "-")

        mock_request.reset_mock()
        mock_request.side_effect = mock_request_side_effect
        document.action_invoicexpress_verify_issuing_account()
        document.invalidate_recordset()
        self.assertEqual(document.provider_account, "account")
        self.assertEqual(document.action_open_related_document()["res_id"], invoice.id)
        self.assertEqual(document.doc_remote_id, remote_id)
        self.assertEqual(document.name, doc_name)
        self.assertEqual(document.state, "done")
        self.assertEqual(
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search_count([("doc_remote_id", "=", remote_id)]),
            1,
        )
        mock_request.assert_called_once()
        self.assertEqual(mock_request.call_args[0][0], "GET")

        document.action_cancel_document()
        self.assertEqual(document.state, "cancel")

    @patch("requests.request")
    def test_rowless_legacy_invoice_cannot_cancel_on_unverified_account(
        self, mock_request
    ):
        """A legacy invoice with no registry row and no recorded account
        cannot cancel its remote document — the rowless path refuses
        rather than annul on an unverified account."""
        mock_request.side_effect = mock_request_side_effect
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        invoice.action_post()
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)]
            )
        )
        self._set_fixture_issuing_account(document, "-")
        invoice.invoicexpress_issued_account = False
        # No registry row and no source snapshot: nothing records which
        # InvoiceXpress account issued the document.
        document.unlink()
        mock_request.reset_mock()

        with self.assertRaisesRegex(
            UserError, "Verify the issuing InvoiceXpress account"
        ):
            invoice.with_context(
                l10n_pt_doc_cancel_reason="Emitida por engano"
            ).button_cancel()
        mock_request.assert_not_called()
        self.assertEqual(invoice.state, "posted")

    @patch("requests.request")
    def test_legacy_receipt_verifies_before_cancellation(self, mock_request):
        """A receipt issued before account tracking refuses to cancel
        until its account is verified: the remote read must return the
        receipt's own legal number on the receipts endpoint, and only
        then does the annulment go through."""
        mock_request.side_effect = mock_request_side_effect
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        invoice.action_post()
        payment = self._pay(invoice)
        document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [
                    ("source_model", "=", "account.payment"),
                    ("source_id", "=", payment.id),
                ]
            )
        )
        self.assertEqual(document.document_kind, "receipt")
        # A genuinely old issue carries no account evidence anywhere.
        self._set_fixture_issuing_account(document, "-")
        payment.invoicexpress_issued_account = False
        remote_id = document.doc_remote_id
        doc_name = document.name
        mock_request.reset_mock()

        with self.assertRaisesRegex(
            UserError, "Verify the issuing InvoiceXpress account"
        ):
            document.action_cancel_document()
        mock_request.assert_not_called()
        self.assertEqual(document.state, "done")

        # A remote receipt numbered differently cannot vouch for the
        # issuing account.
        mock_request.side_effect = None
        mock_request.return_value = mock_response(
            {
                "receipt": {
                    "id": int(remote_id),
                    "inverted_sequence_number": "OTHER/1",
                    "status": "final",
                }
            }
        )
        with self.assertRaisesRegex(UserError, "does not match"):
            document.action_invoicexpress_verify_issuing_account()
        mock_request.assert_called_once()
        self.assertEqual(mock_request.call_args[0][0], "GET")
        self.assertEqual(document.provider_account, "-")

        mock_request.reset_mock()
        mock_request.side_effect = mock_request_side_effect
        document.action_invoicexpress_verify_issuing_account()
        document.invalidate_recordset()
        self.assertEqual(document.provider_account, "account")
        self.assertEqual(document.action_open_related_document()["res_id"], payment.id)
        self.assertEqual(document.doc_remote_id, remote_id)
        self.assertEqual(document.name, doc_name)
        self.assertEqual(document.doc_type, "RG")
        self.assertEqual(document.state, "done")
        self.assertEqual(
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search_count([("doc_remote_id", "=", remote_id)]),
            1,
        )
        mock_request.assert_called_once()
        self.assertEqual(mock_request.call_args[0][0], "GET")
        self.assertIn(f"/receipts/{remote_id}.json", mock_request.call_args[0][1])

        document.action_cancel_document()
        self.assertEqual(document.state, "cancel")

    @patch("requests.request")
    def test_cancel_fiscal_document_row_voids_only_that_document(self, mock_request):
        """Anular on an invoice's fiscal document row voids that remote
        document; the invoice itself stays posted."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        document = self.env["l10n_pt.fiscal.document"].search(
            [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)],
            limit=1,
        )
        self.assertEqual(document.state, "done")
        mock_request.reset_mock()

        document.cancel_reason = "Emitida por engano"
        document.action_cancel_document()

        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 1)
        self.assertIn(
            f"/{document.doc_remote_id}/change-state.json", cancel_calls[0].args[1]
        )
        payload = json.loads(cancel_calls[0].kwargs["data"])["invoice"]
        self.assertEqual(payload["state"], "canceled")
        self.assertEqual(payload["message"], "Emitida por engano")
        document.invalidate_recordset()
        invoice.invalidate_recordset()
        self.assertEqual(document.state, "cancel")
        self.assertEqual(invoice.state, "posted")

    @patch("requests.request")
    def test_provider_timeout_surfaces_retryable_error(self, mock_request):
        """Confirming an invoice while InvoiceXpress is unreachable
        fails with a clean retryable error — not an internal server
        error — and leaves the invoice in draft for a later retry."""
        mock_request.side_effect = requests.exceptions.ReadTimeout(
            "HTTPSConnectionPool: Read timed out. (read timeout=15)"
        )
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)

        with self.assertRaises(UserError) as raised:
            invoice.action_post()

        self.assertIn("Could not connect to InvoiceXpress", str(raised.exception))
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(invoice.l10n_pt_doc_id)

    @patch("requests.request")
    def test_draft_print_previews_invoicexpress_render(self, mock_request):
        """Printing a draft invoice downloads the InvoiceXpress draft
        render instead of the native report; editing and printing again
        updates the same remote draft rather than minting a new one."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)

        with self._download_pdf():
            action = invoice.action_print_pdf()
        invoice.invalidate_recordset()

        self.assertEqual(action["type"], "ir.actions.act_url")
        self.assertTrue(invoice.invoicexpress_draft_id)
        creates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST"
            and call.args[1].endswith("/invoice_receipts.json")
        ]
        self.assertEqual(len(creates), 1)
        attachment = self.env["ir.attachment"].search(
            [
                ("res_model", "=", "account.move"),
                ("res_id", "=", invoice.id),
                ("name", "=", "draft-preview.pdf"),
            ]
        )
        self.assertTrue(attachment)
        self.assertIn(f"/web/content/{attachment.id}", action["url"])
        first_content = attachment.raw
        mock_request.reset_mock()

        # Editing the invoice and printing again refreshes the remote
        # draft in place and rewrites the same preview attachment.
        invoice.invoice_line_ids[0].quantity = 5
        with self._download_pdf(self._make_pdf(300)):
            invoice.action_print_pdf()
        updates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and f"/invoice_receipts/{invoice.invoicexpress_draft_id}.json"
            in call.args[1]
        ]
        self.assertEqual(len(updates), 1)
        sent = json.loads(updates[0].kwargs["data"])["invoice"]
        self.assertEqual(sent["items"][0]["quantity"], 5)
        creates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST"
            and call.args[1].endswith("/invoice_receipts.json")
        ]
        self.assertFalse(creates)
        invoice.invalidate_recordset()
        attachment.invalidate_recordset()
        self.assertNotEqual(attachment.raw, first_content)

    @patch("requests.request")
    def test_draft_preview_finalizes_in_place_on_post(self, mock_request):
        """Posting a previewed invoice finalizes the existing remote
        draft instead of creating a second document."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            invoice.action_print_pdf()
        invoice.invalidate_recordset()
        draft_id = invoice.invoicexpress_draft_id
        self.assertTrue(draft_id)
        mock_request.reset_mock()

        invoice.action_post()

        invoice.invalidate_recordset()
        self.assertEqual(invoice.l10n_pt_doc_id, draft_id)
        self.assertFalse(invoice.invoicexpress_draft_id)
        self.assertTrue(invoice.l10n_pt_doc_number)
        creates = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST"
            and call.args[1].endswith("/invoice_receipts.json")
        ]
        self.assertFalse(creates)
        finalize = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and f"/invoice_receipts/{draft_id}/change-state.json" in call.args[1]
            and json.loads(call.kwargs["data"])["invoice"]["state"] == "finalized"
        ]
        self.assertEqual(len(finalize), 1)

    @patch("requests.request")
    def test_draft_cancel_and_delete_propagate_to_invoicexpress(self, mock_request):
        """Cancelling or deleting a previewed draft invoice deletes the
        remote draft through the API."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        cancelled = self._make_invoice_with_taxes(tax)
        deleted = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            cancelled.action_print_pdf()
            deleted.action_print_pdf()
        cancelled.invalidate_recordset()
        deleted.invalidate_recordset()
        cancelled_draft = cancelled.invoicexpress_draft_id
        deleted_draft = deleted.invoicexpress_draft_id
        mock_request.reset_mock()

        cancelled.button_cancel()
        deleted.unlink()

        deleted_states = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and "change-state.json" in call.args[1]
            and json.loads(call.kwargs["data"])["invoice"]["state"] == "deleted"
        ]
        targets = [call.args[1] for call in deleted_states]
        self.assertTrue(
            any(
                f"/invoice_receipts/{cancelled_draft}/change-state.json" in url
                for url in targets
            )
        )
        self.assertTrue(
            any(
                f"/invoice_receipts/{deleted_draft}/change-state.json" in url
                for url in targets
            )
        )
        cancelled.invalidate_recordset()
        self.assertFalse(cancelled.invoicexpress_draft_id)

    @patch("requests.request")
    def test_post_after_account_change_creates_instead_of_updating_remote_draft(
        self, mock_request
    ):
        """A draft previewed on one InvoiceXpress account is not reused
        after switching accounts: posting creates the document on the
        connected account instead of updating the foreign draft."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            invoice.action_print_pdf()
        invoice.invalidate_recordset()
        draft_id = invoice.invoicexpress_draft_id
        self.assertTrue(draft_id)

        self.provider.invoicexpress_account_name = "DIFFERENT"
        mock_request.reset_mock()

        invoice.action_post()

        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        writes = [
            call
            for call in mock_request.call_args_list
            if call.args[0] in ("POST", "PUT") and "/invoice_receipts" in call.args[1]
        ]
        self.assertTrue(writes)
        self.assertEqual(writes[0].args[0], "POST")
        self.assertEqual(
            writes[0].args[1],
            "https://DIFFERENT.app.invoicexpress.com/invoice_receipts.json",
        )
        self.assertFalse(
            [
                call
                for call in mock_request.call_args_list
                if call.args[0] == "PUT"
                and f"/invoice_receipts/{draft_id}.json" in call.args[1]
            ]
        )
        row = invoice.l10n_pt_fiscal_document_ids
        self.assertEqual(row.provider_account, "different")

    @patch("requests.request")
    def test_cancel_after_account_change_does_not_delete_remote_draft(
        self, mock_request
    ):
        """Cancelling a draft previewed on another InvoiceXpress
        account leaves the remote draft untouched — the switch means
        the draft is not ours to delete — and only clears the local
        pointer."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        with self._download_pdf():
            invoice.action_print_pdf()
        invoice.invalidate_recordset()
        self.assertTrue(invoice.invoicexpress_draft_id)

        self.provider.invoicexpress_account_name = "DIFFERENT"
        mock_request.reset_mock()

        invoice.button_cancel()

        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "cancel")
        self.assertFalse(invoice.invoicexpress_draft_id)
        mock_request.assert_not_called()

    def _make_ft_invoice(self, *taxes):
        """An FT invoice: plain invoices are the ones receipts liquidate."""
        return self._make_invoice_with_taxes(*taxes, doc_type="invoice")

    def _pay(self, invoices, amount=None, group=False):
        """Register and post a payment settling ``invoices``.

        The register wizard posts the payment before reconciling it;
        the receipt is issued when the partial reconciles link the
        payment to the issued invoice, inside this call. ``group``
        maps to the wizard's Group Payments option.
        """
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoices.ids)
            .create({})
        )
        if amount is not None:
            wizard.amount = amount
        if group:
            wizard.group_payment = True
        wizard.with_context(dont_redirect_to_payments=True).action_create_payments()
        return self.env["account.payment"].search(
            [("partner_id", "=", invoices[0].partner_id.id)],
            order="id desc",
            limit=1,
        )

    @staticmethod
    def _receipt_calls(mock_request):
        return [
            call
            for call in mock_request.call_args_list
            if "partial_payments.json" in call.args[1]
        ]

    @patch("requests.request")
    def test_receipt_automation_can_be_disabled(self, mock_request):
        """With automatic receipts off, paying an issued FT invoice
        reconciles normally without requesting an InvoiceXpress receipt."""
        mock_request.side_effect = mock_request_side_effect
        self.assertEqual(self.provider.receipt_policy, "automatic")
        self.provider.receipt_policy = "manual"
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FT")
        mock_request.reset_mock()

        payment = self._pay(invoice)
        payment.invalidate_recordset()

        self.assertIn(payment.state, ("paid", "reconciled"))
        self.assertFalse(payment.l10n_pt_doc_id)
        self.assertFalse(self._receipt_calls(mock_request))

    @patch("requests.request")
    def test_payment_issues_receipt_for_settled_invoice(self, mock_request):
        """Paying an issued FT invoice receipts it through a partial payment."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FT")

        payment = self._pay(invoice)
        payment.invalidate_recordset()

        self.assertIn(payment.state, ("paid", "reconciled"))
        self.assertEqual(payment.l10n_pt_doc_type, "RG")
        self.assertTrue(payment.l10n_pt_doc_id)
        self.assertTrue(payment.l10n_pt_doc_number.startswith("RG MYSEQ/"))
        calls = self._receipt_calls(mock_request)
        self.assertEqual(len(calls), 1)
        self.assertIn(
            f"documents/{invoice.l10n_pt_doc_id}/partial_payments.json",
            calls[0].args[1],
        )
        payload = json.loads(calls[0].kwargs["data"])["partial_payment"]
        self.assertEqual(payload["amount"], invoice.amount_total)
        self.assertEqual(payload["payment_date"], payment.date.strftime("%d/%m/%Y"))
        self.assertEqual(payload["payment_mechanism"], "TB")
        fiscal_document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [("source_model", "=", payment._name), ("source_id", "=", payment.id)]
            )
        )
        self.assertEqual(fiscal_document.document_kind, "receipt")
        self.assertEqual(fiscal_document.doc_type, "RG")
        self.assertEqual(fiscal_document.amount_total, invoice.amount_total)

    @patch("requests.request")
    def test_partial_payment_receipts_applied_amount(self, mock_request):
        """A partial payment receipts only the amount applied to the invoice."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()

        payment = self._pay(invoice, amount=1.0)
        payment.invalidate_recordset()

        self.assertTrue(payment.l10n_pt_doc_id)
        payload = json.loads(self._receipt_calls(mock_request)[0].kwargs["data"])[
            "partial_payment"
        ]
        self.assertEqual(payload["amount"], 1.0)
        self.assertLess(payload["amount"], invoice.amount_total)

    @patch("requests.request")
    def test_payment_after_credit_note_receipts_only_the_paid_amount(
        self, mock_request
    ):
        """An advance credited by a credit note leaves only the open
        balance to pay: the receipt covers the payment alone, not the
        part the credit note already settled."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        credit_note = self._make_ft_invoice(tax)
        credit_note.move_type = "out_refund"
        # The credit covers only part of the invoice, leaving an open
        # balance the customer still has to pay.
        credit_note.invoice_line_ids.write({"quantity": 0.5})
        credit_note.action_post()
        receivable = lambda move: move.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable"
        )
        (receivable(invoice) + receivable(credit_note)).reconcile()
        invoice.invalidate_recordset()
        open_amount = invoice.amount_total - credit_note.amount_total
        self.assertEqual(invoice.amount_residual, open_amount)

        payment = self._pay(invoice)
        payment.invalidate_recordset()

        self.assertTrue(payment.l10n_pt_doc_id)
        payload = json.loads(self._receipt_calls(mock_request)[0].kwargs["data"])[
            "partial_payment"
        ]
        self.assertEqual(payload["amount"], open_amount)
        self.assertLess(payload["amount"], invoice.amount_total)

    @patch("requests.request")
    def test_credit_note_without_known_issuer_keeps_local_reconciliation(
        self, mock_request
    ):
        """A credit note whose issuing account was never recorded still
        settles its books locally: fully offsetting it against the
        original invoice reconciles both to zero residual without any
        remote write — the unknown issuer must not trigger the
        post-commit settlement call, and the original invoice keeps its
        own receipt-based settlement path."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        # A standalone credit note — created as one so it carries the NC
        # document type — fully offsetting the invoice. Posting does not
        # auto-reconcile it with the original; the offset only happens
        # through the explicit reconciliation below, after the credit
        # note already carries its remote document.
        credit = self._make_invoice_with_taxes(
            tax, doc_type="invoice", move_type="out_refund"
        )
        credit.action_post()
        self.assertEqual(credit.l10n_pt_doc_type, "NC")

        row = credit.l10n_pt_fiscal_document_ids
        self._set_fixture_issuing_account(row, "-")
        credit.invoicexpress_issued_account = False
        mock_request.reset_mock()

        receivable = lambda move: move.line_ids.filtered(
            lambda line: line.account_id.account_type == "asset_receivable"
        )
        (receivable(invoice) + receivable(credit)).reconcile()

        invoice.invalidate_recordset()
        credit.invalidate_recordset()
        self.assertEqual(invoice.amount_residual, 0)
        self.assertEqual(credit.amount_residual, 0)
        self.assertEqual(invoice.payment_state, "reversed")
        self.assertEqual(credit.payment_state, "paid")
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_payment_requires_verified_issuer_before_receipting_legacy_invoice(
        self, mock_request
    ):
        """Paying an invoice issued before account tracking is refused
        until its account is verified: no payment is registered and no
        remote receipt is requested on an unverified account."""
        mock_request.side_effect = mock_request_side_effect
        invoice = self._make_ft_invoice(self._make_invoice_tax("IVA23", 23))
        invoice.action_post()
        row = invoice.l10n_pt_fiscal_document_ids
        self._set_fixture_issuing_account(row, "-")
        invoice.invoicexpress_issued_account = False
        payments = self.env["account.payment"]
        domain = [("partner_id", "=", invoice.partner_id.id)]
        original_payments = payments.search(domain)
        residual = invoice.amount_residual
        mock_request.reset_mock()

        with (
            self.assertRaisesRegex(
                UserError, "Verify the issuing InvoiceXpress account"
            ),
            self.env.cr.savepoint(),
        ):
            self._pay(invoice)
        mock_request.assert_not_called()
        self.assertEqual(payments.search(domain), original_payments)
        self.assertEqual(invoice.amount_residual, residual)

        row.action_invoicexpress_verify_issuing_account()
        mock_request.reset_mock()
        payment = self._pay(invoice)
        self.assertTrue(payment.l10n_pt_doc_id)
        self.assertEqual(len(self._receipt_calls(mock_request)), 1)

    @patch("requests.request")
    def test_grouped_payment_checks_all_invoice_accounts_before_any_receipt(
        self, mock_request
    ):
        """A grouped payment settling two invoices checks every
        invoice's issuing account before receipting any of them: one
        invoice issued on a different account stops the whole batch
        before the first remote call."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        (invoice1 | invoice2).action_post()
        row = invoice2.l10n_pt_fiscal_document_ids
        self._set_fixture_issuing_account(row, "other-account")
        payments = self.env["account.payment"]
        domain = [("partner_id", "=", invoice1.partner_id.id)]
        original_payments = payments.search(domain)
        residual1 = invoice1.amount_residual
        residual2 = invoice2.amount_residual
        mock_request.reset_mock()

        with (
            self.assertRaisesRegex(UserError, "Configure the original account"),
            self.env.cr.savepoint(),
        ):
            self._pay(invoice1 | invoice2, group=True)
        mock_request.assert_not_called()
        self.assertEqual(payments.search(domain), original_payments)
        self.assertEqual(invoice1.amount_residual, residual1)
        self.assertEqual(invoice2.amount_residual, residual2)

    @patch("requests.request")
    def test_payment_settling_several_invoices_receipts_each(self, mock_request):
        """One payment covering two invoices issues one receipt per
        invoice, each for the amount applied to its invoice."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        (invoice1 | invoice2).action_post()

        payment = self._pay(invoice1 | invoice2, group=True)
        payment.invalidate_recordset()

        self.assertTrue(payment.l10n_pt_doc_id)
        calls = self._receipt_calls(mock_request)
        self.assertEqual(len(calls), 2)
        receipted_invoices = {
            int(call.args[1].split("documents/")[1].split("/")[0]) for call in calls
        }
        self.assertEqual(
            receipted_invoices,
            {int(invoice1.l10n_pt_doc_id), int(invoice2.l10n_pt_doc_id)},
        )
        rows = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [
                    ("source_model", "=", payment._name),
                    ("source_id", "=", payment.id),
                    ("document_kind", "=", "receipt"),
                ]
            )
        )
        self.assertEqual(len(rows), 2)

    @patch("requests.request")
    def test_cancel_payment_voids_every_remote_receipt(self, mock_request):
        """Cancelling a multi-invoice payment annuls every receipt."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        (invoice1 | invoice2).action_post()
        payment = self._pay(invoice1 | invoice2, group=True)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        mock_request.reset_mock()

        payment.action_cancel()
        payment.invalidate_recordset()

        self.assertEqual(payment.state, "canceled")
        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "receipts/" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 2)

    @patch("requests.request")
    def test_fr_invoice_cannot_be_receipted(self, mock_request):
        """An FR invoice is paid at issuance; a payment settling it
        gets no receipt and reconciles normally."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_invoice_with_taxes(tax)
        invoice.action_post()
        self.assertEqual(invoice.l10n_pt_doc_type, "FR")

        payment = self._pay(invoice)
        payment.invalidate_recordset()

        self.assertIn(payment.state, ("paid", "reconciled"))
        self.assertFalse(payment.l10n_pt_doc_id)
        self.assertFalse(self._receipt_calls(mock_request))

    @patch("requests.request")
    def test_retried_receipt_issuance_recovers_original_receipt(self, mock_request):
        """A receipt registration lost after the provider created it — a
        rollback or crash — is recovered by retrying the issuance: the
        provider replays the original receipt instead of minting a
        duplicate or rejecting the payment on the settled invoice."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        original_doc_id = payment.l10n_pt_doc_id
        self.assertTrue(original_doc_id)

        # The rollback scenario: the remote receipt stands but every
        # local trace of the registration is gone.
        payment.write({"l10n_pt_doc_id": False, "l10n_pt_doc_number": False})
        self.env["l10n_pt.fiscal.document"].sudo().search(
            [("source_model", "=", "account.payment"), ("source_id", "=", payment.id)]
        ).unlink()
        mock_request.reset_mock()

        payment.action_l10n_pt_issue_receipt()
        payment.invalidate_recordset()

        self.assertEqual(payment.l10n_pt_doc_id, original_doc_id)
        self.assertEqual(len(self._receipt_calls(mock_request)), 1)

    @patch("requests.request")
    def test_retried_invoice_issuance_recovers_finalized_document(self, mock_request):
        """An invoice issuance lost after the provider finalized the
        document — a rollback or crash — is recovered by retrying: the
        creation replays the same remote document through the proprietary
        uid, and since it already stands finalized the issuance adopts it
        instead of dying on the provider's finalization rejection."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        invoice.invalidate_recordset()
        original_doc_id = invoice.l10n_pt_doc_id
        original_doc_number = invoice.l10n_pt_doc_number
        self.assertTrue(original_doc_id)

        # The rollback scenario: the remote document stands finalized
        # but every local trace of the issuance is gone.
        invoice.write({"l10n_pt_doc_id": False, "l10n_pt_doc_number": False})
        self.env["l10n_pt.fiscal.document"].sudo().search(
            [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)]
        ).unlink()
        mock_request.reset_mock()

        invoice.l10n_pt_create_document()
        invoice.invalidate_recordset()

        self.assertEqual(invoice.l10n_pt_doc_id, original_doc_id)
        self.assertEqual(invoice.l10n_pt_doc_number, original_doc_number)

    def _recover_wizard(self, record, reference):
        """Run the recovery wizard on ``record`` as the user would."""
        wizard = (
            self.env["l10n.pt.invoicexpress.recover"]
            .with_context(active_model=record._name, active_id=record.id)
            .create({"document_reference": reference})
        )
        return wizard.action_recover()

    @patch("requests.request")
    def test_recover_invoice_adopts_remote_document(self, mock_request):
        """An invoice whose remote document lost its local registration —
        a rollback, or issuance straight in the provider backoffice — is
        re-synchronized by the recovery wizard: the user provides the
        document number and Odoo adopts the remote document as its own."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        invoice.invalidate_recordset()
        original_doc_id = invoice.l10n_pt_doc_id
        original_doc_number = invoice.l10n_pt_doc_number

        # Every local trace of the issuance is gone.
        invoice.write({"l10n_pt_doc_id": False, "l10n_pt_doc_number": False})
        self.env["l10n_pt.fiscal.document"].sudo().search(
            [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)]
        ).unlink()

        self._recover_wizard(invoice, original_doc_number)
        invoice.invalidate_recordset()

        self.assertEqual(invoice.l10n_pt_doc_id, original_doc_id)
        self.assertEqual(invoice.l10n_pt_doc_number, original_doc_number)
        self.assertTrue(
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [("source_model", "=", "account.move"), ("source_id", "=", invoice.id)]
            )
        )

    @patch("requests.request")
    def test_recover_invoice_refuses_total_mismatch(self, mock_request):
        """The recovery wizard refuses a remote document whose total does
        not match the Odoo invoice: adopting it would certify a divergence
        instead of repairing one."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        other_invoice = self._make_ft_invoice(tax)
        other_invoice.invoice_line_ids.price_unit = invoice.amount_total + 100
        other_invoice.action_post()
        other_number = other_invoice.l10n_pt_doc_number
        other_invoice.write({"l10n_pt_doc_id": False, "l10n_pt_doc_number": False})
        invoice.action_post()

        invoice.write({"l10n_pt_doc_id": False, "l10n_pt_doc_number": False})

        with self.assertRaises(UserError):
            self._recover_wizard(invoice, other_number)

    @patch("requests.request")
    def test_recover_with_unknown_reference_fails(self, mock_request):
        """A mistyped or nonexistent reference fails the recovery with a
        clear error: nothing is adopted, so a typo can never glue the
        wrong provider document onto an Odoo record."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        invoice.write({"l10n_pt_doc_id": False, "l10n_pt_doc_number": False})

        with self.assertRaises(UserError):
            self._recover_wizard(invoice, "FT OSI-A/99999")
        with self.assertRaises(UserError):
            self._recover_wizard(invoice, "99999999")
        with self.assertRaises(UserError):
            self._recover_wizard(
                invoice, "https://account.web.invoicexpress.com/invoices/99999999"
            )
        invoice.invalidate_recordset()

        self.assertFalse(invoice.l10n_pt_doc_id)
        self.assertFalse(invoice.l10n_pt_doc_number)

    @patch("requests.request")
    def test_recover_receipt_adopts_remote_receipt(self, mock_request):
        """A payment whose receipt was minted remotely but never registered
        locally — the settled-invoice error blocking every reissue — is
        re-synchronized by the recovery wizard adopting the remote receipt."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        original_doc_id = payment.l10n_pt_doc_id
        original_doc_number = payment.l10n_pt_doc_number
        self.assertTrue(original_doc_id)

        # Every local trace of the receipt registration is gone.
        payment.write({"l10n_pt_doc_id": False, "l10n_pt_doc_number": False})
        self.env["l10n_pt.fiscal.document"].sudo().search(
            [("source_model", "=", "account.payment"), ("source_id", "=", payment.id)]
        ).unlink()

        self._recover_wizard(payment, original_doc_number)
        payment.invalidate_recordset()

        self.assertEqual(payment.l10n_pt_doc_id, original_doc_id)
        self.assertEqual(payment.l10n_pt_doc_number, original_doc_number)

    @patch("requests.request")
    def test_cancel_payment_voids_remote_receipt(self, mock_request):
        """Cancelling the payment annuls the remote receipt first."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        mock_request.reset_mock()

        payment.action_cancel()
        payment.invalidate_recordset()

        self.assertEqual(payment.state, "canceled")
        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "receipts/" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 1)
        self.assertIn(
            f"receipts/{payment.l10n_pt_doc_id or '23456789'}/change-state.json",
            cancel_calls[0].args[1],
        )
        self.assertEqual(
            json.loads(cancel_calls[0].kwargs["data"]),
            {"receipt": {"state": "canceled", "message": "Anulado no Odoo"}},
        )

    def _make_pdf(self, size=200):
        """Return the bytes of a valid one-page blank PDF."""
        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(size, size)
        writer.write(buffer)
        return buffer.getvalue()

    def _download_pdf(self, pdf=None):
        """Patch the signed-URL download to serve a blank PDF page."""
        return patch(
            "requests.get",
            return_value=Mock(status_code=200, content=pdf or self._make_pdf()),
        )

    @patch("requests.request")
    def test_print_receipt_downloads_pdf_and_pins_preview(self, mock_request):
        """Printing the payment downloads the receipt PDF and pins it
        as the record's main attachment preview."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        self.assertTrue(payment.l10n_pt_doc_id)
        mock_request.reset_mock()

        with self._download_pdf():
            action = payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()

        self.assertEqual(action["type"], "ir.actions.act_url")
        attachment = payment.message_main_attachment_id
        self.assertTrue(attachment)
        self.assertEqual(attachment.name, f"{payment.l10n_pt_doc_number}.pdf")
        self.assertIn(f"/web/content/{attachment.id}", action["url"])
        fiscal_document = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [("source_model", "=", payment._name), ("source_id", "=", payment.id)]
            )
        )
        self.assertEqual(fiscal_document.pdf_attachment_id, attachment)
        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf/" in call.args[1]
        ]
        self.assertEqual(len(pdf_calls), 1)
        self.assertIn(f"api/pdf/{payment.l10n_pt_doc_id}.json", pdf_calls[0].args[1])

    @patch("requests.request")
    def test_print_after_cancel_downloads_annulled_receipt_pdf(self, mock_request):
        """Printing a voided receipt downloads the annulled PDF version
        instead of re-serving the copy cached before the cancel."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()

        issued_pdf = self._make_pdf(200)
        with self._download_pdf(issued_pdf):
            payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()
        issued_attachment = payment.message_main_attachment_id
        self.assertEqual(bytes(issued_attachment.raw), issued_pdf)

        payment.action_cancel()
        payment.invalidate_recordset()
        mock_request.reset_mock()

        annulled_pdf = self._make_pdf(300)
        with self._download_pdf(annulled_pdf):
            payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()

        # The annulled version was fetched again from the provider and
        # is the pinned preview; the pre-annulment copy stays in the
        # chatter as a detached audit artifact.
        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf/" in call.args[1]
        ]
        self.assertEqual(len(pdf_calls), 1)
        annulled_attachment = payment.message_main_attachment_id
        self.assertNotEqual(annulled_attachment, issued_attachment)
        self.assertEqual(bytes(annulled_attachment.raw), annulled_pdf)
        self.assertIn("detached", issued_attachment.name)

    @patch("requests.request")
    def test_print_merges_every_receipt_pdf(self, mock_request):
        """Printing a multi-invoice payment fetches every receipt PDF
        and serves them merged in a single document."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice1 = self._make_ft_invoice(tax)
        invoice2 = self._make_ft_invoice(tax)
        (invoice1 | invoice2).action_post()
        payment = self._pay(invoice1 | invoice2, group=True)
        payment.invalidate_recordset()
        mock_request.reset_mock()

        with self._download_pdf():
            action = payment.action_l10n_pt_print_pdf()
        payment.invalidate_recordset()

        pdf_calls = [
            call for call in mock_request.call_args_list if "api/pdf/" in call.args[1]
        ]
        self.assertEqual(len(pdf_calls), 2)
        attachment = payment.message_main_attachment_id
        self.assertEqual(attachment.name, f"{payment.name}-receipts.pdf")
        self.assertIn(f"/web/content/{attachment.id}", action["url"])
        pages = len(PdfFileReader(BytesIO(attachment.raw)).pages)
        self.assertEqual(pages, 2)
        rows = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .search(
                [("source_model", "=", payment._name), ("source_id", "=", payment.id)]
            )
        )
        self.assertTrue(all(row.pdf_attachment_id for row in rows))

    @patch("requests.request")
    def test_cancel_wizard_sends_reason_to_provider(self, mock_request):
        """The Cancel wizard's reason is the annulment message sent
        to InvoiceXpress."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        payment = self._pay(invoice)
        payment.invalidate_recordset()
        mock_request.reset_mock()

        wizard = self.env["l10n_pt.payment.cancel"].create(
            {"payment_ids": payment.ids, "reason": "Pagamento duplicado"}
        )
        wizard.action_cancel()
        payment.invalidate_recordset()

        self.assertEqual(payment.state, "canceled")
        cancel_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "receipts/" in call.args[1]
        ]
        self.assertEqual(len(cancel_calls), 1)
        self.assertEqual(
            json.loads(cancel_calls[0].kwargs["data"]),
            {"receipt": {"state": "canceled", "message": "Pagamento duplicado"}},
        )
        self.assertEqual(payment.l10n_pt_doc_cancel_reason, "Pagamento duplicado")

    @patch("requests.request")
    def test_settings_test_connection_reports_success(self, mock_request):
        """The Settings test button reports a successful connection."""
        mock_request.side_effect = mock_request_side_effect
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "success")
        self.assertTrue(
            any("taxes.json" in call.args[1] for call in mock_request.call_args_list)
        )

    @patch("requests.request")
    def test_connection_recovers_from_rate_limited_reads(self, mock_request):
        """The connection probe recovers after waiting for the provider."""
        limited = mock_response({}, status_code=429)
        limited.headers = {"Retry-After": "3"}
        no_header = mock_response({}, status_code=429)
        no_header.headers = {}
        mock_request.side_effect = [
            limited,
            no_header,
            mock_response({"taxes": []}, status_code=200),
        ]
        settings = self.env["res.config.settings"].create({})
        self.company.vat = False
        with patch(
            "odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress.sleep",
            create=True,
        ) as wait:
            action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "success")
        self.assertEqual(mock_request.call_count, 3)
        self.assertEqual([call.args[0] for call in wait.call_args_list], [3, 4])

    @patch("requests.request")
    def test_connection_does_not_wait_past_retry_budget(self, mock_request):
        """A long provider cooldown is reported rather than blocking the caller."""
        limited = mock_response({}, status_code=429)
        limited.headers = {"Retry-After": "60"}
        mock_request.return_value = limited
        settings = self.env["res.config.settings"].create({})
        with patch(
            "odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress.sleep",
            create=True,
        ) as wait:
            action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "warning")
        self.assertIn("429", action["params"]["message"])
        self.assertEqual(mock_request.call_count, 1)
        wait.assert_not_called()

    @patch("requests.request")
    def test_settings_test_connection_confirms_matching_vat(self, mock_request):
        """A company VAT matching the InvoiceXpress account fiscal id is
        confirmed in the success message, prefix and spaces aside."""
        mock_request.side_effect = mock_request_side_effect
        self.company.vat = "PT 516.094.564"
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "success")
        self.assertIn("VAT", action["params"]["message"])

    @patch("requests.request")
    def test_settings_test_connection_warns_on_vat_mismatch(self, mock_request):
        """A company VAT differing from the InvoiceXpress account fiscal
        id warns that documents would be certified under the wrong company."""
        mock_request.side_effect = mock_request_side_effect
        self.company.vat = "PT500000000"
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "warning")
        self.assertIn("PT500000000", action["params"]["message"])
        self.assertIn("516094564", action["params"]["message"])

    @patch("requests.request")
    def test_settings_test_connection_warns_without_credentials(self, mock_request):
        """Missing company credentials surface as a warning, not a call."""
        self.provider.write({"invoicexpress_api_key": False})
        settings = self.env["res.config.settings"].create({})
        action = settings.action_l10n_pt_invoicexpress_test_connection()
        self.assertEqual(action["params"]["type"], "warning")
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_legacy_vat_moss_settles_on_its_remote_endpoint(self, mock_request):
        """A migrated VAT MOSS invoice follows the same receipt flow as any
        invoice: no settle state change, its payments liquidate it through
        RG receipts — the moss endpoints are a tax-reporting vocabulary,
        not a different document kind."""
        mock_request.side_effect = mock_request_side_effect
        tax = self._make_invoice_tax("IVA23", 23)
        invoice = self._make_ft_invoice(tax)
        invoice.action_post()
        invoice.write({"invoicexpress_remote_doc_type": "vat_moss_invoice"})
        mock_request.reset_mock()

        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"amount": invoice.amount_total})
        )
        wizard.action_create_payments()

        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "paid")
        settle_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT"
            and "change-state.json" in call.args[1]
            and json.loads(call.kwargs["data"]).get("invoice", {}).get("state")
            == "settled"
        ]
        self.assertFalse(settle_calls)
        self.assertTrue(self._receipt_calls(mock_request))

    def _make_invoice_with_taxes(
        self,
        *taxes,
        invoice_date=True,
        doc_type="invoice_receipt",
        move_type="out_invoice",
    ):
        provider = self.provider
        self.sale_journals.write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "invoicexpress_doc_type": doc_type,
            }
        )
        move_form = Form(self.AccountMove.with_context(default_move_type=move_type))
        if invoice_date:
            move_form.invoice_date = fields.Date.today()
        move_form.partner_id = self.partnerA
        for tax in taxes:
            with move_form.invoice_line_ids.new() as line:
                line.product_id = self.productA
                line.tax_ids.clear()
                line.tax_ids.add(tax)
        return move_form.save()

    def _make_invoice_tax(self, name, amount, reason=False):
        tax_group = self.env["account.tax.group"].create(
            {
                "name": f"{name} group",
                "country_id": self.pt_country.id,
                "l10n_pt_tax_region": "PT",
            }
        )
        return self.AccountTax.create(
            {
                "name": name,
                "type_tax_use": "sale",
                "amount": amount,
                "amount_type": "percent",
                "country_id": self.pt_country.id,
                "tax_group_id": tax_group.id,
                "l10n_pt_tax_exemption_reason": reason,
            }
        )

    def _get_sent_payload(self, mock_request, endpoint):
        return next(
            json.loads(call.kwargs["data"])["invoice"]
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith(f"/{endpoint}")
        )

    def _get_sent_invoice(self, mock_request):
        return self._get_sent_payload(mock_request, "invoice_receipts.json")


@common.tagged("-standard", "-at_install", "post_install", "invoicexpress_live")
class TestInvoiceXpressLive(common.TransactionCase):
    @mute_logger(
        "odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress",
        "urllib3.connectionpool",
    )
    def test_list_taxes(self):
        """A configured journal can authenticate and read the remote tax list."""
        account_name = os.environ.get("INVOICEXPRESS_ACCOUNT_NAME")
        api_key = os.environ.get("INVOICEXPRESS_API_KEY")
        company_vat = os.environ.get("INVOICEXPRESS_COMPANY_VAT")
        if not account_name or not api_key or not company_vat:
            self.skipTest(
                "Set INVOICEXPRESS_ACCOUNT_NAME, INVOICEXPRESS_API_KEY "
                "and INVOICEXPRESS_COMPANY_VAT to run this live test."
            )
        company = self.env.company
        pt_country = self.env.ref("base.pt")
        provider = self.env["l10n_pt.fiscal.provider"].create(
            {"name": "InvoiceXpress", "code": "invoicexpress"}
        )
        company.write(
            {
                "country_id": pt_country.id,
                "account_fiscal_country_id": pt_country.id,
                "vat": company_vat,
                "invoicexpress_provider_id": provider.id,
            }
        )
        provider.write(
            {
                "invoicexpress_account_name": account_name,
                "invoicexpress_api_key": api_key,
            }
        )
        journal = self.env["account.journal"].create(
            {
                "name": "InvoiceXpress Live Test",
                "type": "sale",
                "company_id": company.id,
            }
        )
        try:
            response = provider._call(journal, "taxes.json", raise_errors=False)
        except ValueError:
            raise AssertionError("InvoiceXpress did not return valid JSON.") from None
        except requests.RequestException:
            raise AssertionError("Could not connect to InvoiceXpress.") from None
        self.assertEqual(
            response.status_code, 200, "InvoiceXpress tax list request failed."
        )
        try:
            payload = response.json()
        except ValueError:
            raise AssertionError("InvoiceXpress did not return valid JSON.") from None
        self.assertIsInstance(
            payload.get("taxes") if isinstance(payload, dict) else None, list
        )
