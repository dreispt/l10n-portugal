# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import Form, common

from odoo.addons.l10n_pt_account_invoicexpress.tests.invoicexpress_mock import (
    mock_request_side_effect,
)
from odoo.addons.l10n_pt_stock_invoicexpress.tests.test_invoicexpress import (
    TestInvoiceXpressStock,
)


@common.tagged("-at_install", "post_install")
class TestPickingNoteObservations(TestInvoiceXpressStock):
    def _make_delivery(self):
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        picking_form.scheduled_date = fields.Datetime.now() + timedelta(days=1)
        with picking_form.move_ids.new() as move_line:
            move_line.product_id = self.productA
            move_line.product_uom_qty = 2
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.filtered(
            lambda ml: ml.product_id == self.productA
        ).quantity = 2.0
        return picking

    def _create_payloads(self, mock_request):
        return [
            json.loads(call.kwargs["data"])["transport"]
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and "transports.json" in call.args[1]
        ]

    @patch("requests.request")
    def test_customer_note_prints_on_the_guide(self, mock_request):
        """The warehouse writes the customer's delivery instructions on the
        picking — "leave at the back door, ring twice" — so the carrier sees
        them on the printed Guia they carry with the goods."""
        mock_request.side_effect = mock_request_side_effect
        picking = self._make_delivery()
        picking.customer_note = "Leave at the back door, ring twice"

        picking.button_validate()

        payloads = self._create_payloads(mock_request)
        self.assertTrue(payloads, "a transport document was issued")
        self.assertEqual(
            payloads[0].get("observations"), "Leave at the back door, ring twice"
        )

    @patch("requests.request")
    def test_no_note_sends_no_observations(self, mock_request):
        """A routine delivery carries no instructions; the guide must not
        invent an empty observations field."""
        mock_request.side_effect = mock_request_side_effect
        picking = self._make_delivery()

        picking.button_validate()

        payloads = self._create_payloads(mock_request)
        self.assertTrue(payloads, "a transport document was issued")
        self.assertNotIn("observations", payloads[0])

    @patch("requests.request")
    def test_internal_note_stays_off_the_guide(self, mock_request):
        """The warehouse's internal note — "customer disputed the last
        invoice" — is never printed on a document the customer can see."""
        mock_request.side_effect = mock_request_side_effect
        picking = self._make_delivery()
        picking.note = "Customer disputed the last invoice"

        picking.button_validate()

        payloads = self._create_payloads(mock_request)
        self.assertTrue(payloads, "a transport document was issued")
        self.assertNotIn("observations", payloads[0])
