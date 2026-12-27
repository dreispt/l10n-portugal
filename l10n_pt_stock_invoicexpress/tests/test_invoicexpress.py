import json
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, common

from odoo.addons.l10n_pt_account_invoicexpress.tests import invoicexpress_mock
from odoo.addons.l10n_pt_account_invoicexpress.tests.invoicexpress_mock import (
    mock_request_side_effect,
    mock_response,
)
from odoo.addons.l10n_pt_account_invoicexpress.tests.test_invoicexpress import (
    TestInvoiceXpress,
)
from odoo.addons.l10n_pt_stock_fiscal_provider.tests.common import (
    StockFiscalWorkflow,
)


@common.tagged("-at_install", "post_install")
class TestInvoiceXpressStock(StockFiscalWorkflow, TestInvoiceXpress):
    def setUp(self):
        super().setUp()
        self.StockPicking = self.env["stock.picking"]
        stock_location = self.env.ref("stock.stock_location_stock")
        self.warehouse = self.env["stock.warehouse"].search(
            [
                ("lot_stock_id", "=", stock_location.id),
                ("company_id", "=", self.company.id),
            ],
            limit=1,
        )
        if not self.warehouse:
            # Create a warehouse for the test company if none exists
            self.warehouse = self.env["stock.warehouse"].create(
                {
                    "name": "Test Warehouse",
                    "company_id": self.company.id,
                    "lot_stock_id": stock_location.id,
                }
            )
        # Transport documents require a complete address on both ends;
        # the shared customer fixture only carries city/ZIP/country.
        self.partnerA.street = "Rua do Ouro, 1"
        self.warehouse.partner_id.write(
            {
                "street": "Rua da Fábrica, 10",
                "city": "Porto",
                "zip": "4000-001",
                "country_id": self.pt_country.id,
            }
        )
        # Setup defaults for Operation Types
        self.provider._update_default_doctype()
        self.warehouse.out_type_id.write(
            {
                "l10n_pt_doc_provider_id": self.provider.id,
                "l10n_pt_doc_type": "GT",
            }
        )

    @patch("requests.request")
    def test_workflow_issue_and_cancel_delivery_guides(self, mock_request):
        """A delivery and its extra guide use distinct issuance keys."""
        mock_request.side_effect = mock_request_side_effect
        picking = self._make_outgoing_picking()
        self._check_delivery_workflow(picking, self.provider, "GT")
        self.assertEqual(picking.l10n_pt_doc_type, "GT")
        self.assertTrue(picking.l10n_pt_doc_number.startswith("GT "))
        self.assertEqual(
            [
                json.loads(call.kwargs["data"]).get("proprietary_uid")
                for call in mock_request.call_args_list
                if call.args[0] == "POST" and call.args[1].endswith("/transports.json")
            ],
            [f"ODOO-{picking.id}-1", f"ODOO-{picking.id}-2"],
        )

    def _create_exempt_product(self, name="Exempt Product", reason="M01"):
        tax_group = self.env["account.tax.group"].search(
            [("name", "=", "IVA0 group")], limit=1
        )
        if not tax_group:
            tax_group = self.env["account.tax.group"].create(
                {
                    "name": "IVA0 group",
                    "country_id": self.pt_country.id,
                    "l10n_pt_tax_region": "PT",
                }
            )
        tax = self.AccountTax.with_context(chart_template_load=reason is False).create(
            {
                "name": f"IVA0 {reason or 'Without reason'}",
                "type_tax_use": "sale",
                "amount_type": "percent",
                "amount": 0.0,
                "l10n_pt_tax_exemption_reason": reason,
                "country_id": self.pt_country.id,
                "tax_group_id": tax_group.id,
            }
        )
        tax.invoicexpress_id = "12345"
        product = self.ProductProduct.create(
            {
                "name": name,
                "list_price": "10.0",
                "is_storable": True,
                "invoice_policy": "order",
            }
        )
        product.write({"taxes_id": [(6, 0, [tax.id])]})
        return product, tax

    def _sale_journal(self):
        journal = self.sale_journals.filtered(lambda j: j.company_id == self.company)[
            :1
        ]
        self.assertTrue(journal, "No sales journal for the test company")
        return journal

    def _create_sale_order(self, product, tax):
        return self.env["sale.order"].create(
            {
                "partner_id": self.partnerA.id,
                "journal_id": self._sale_journal().id,
                "order_line": [
                    (
                        0,
                        0,
                        {
                            "product_id": product.id,
                            "product_uom_id": product.uom_id.id,
                            "product_uom_qty": 1,
                            "price_unit": 10.0,
                            "tax_ids": [(6, 0, [tax.id])],
                        },
                    )
                ],
            }
        )

    def _create_picking(self, product, quantity=1, extra_product=None):
        """Create and prepare a picking with the given product."""
        products = (product, extra_product) if extra_product else (product,)
        for item in products:
            self.env["stock.quant"]._update_available_quantity(
                item, self.warehouse.lot_stock_id, quantity
            )
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        picking_form.scheduled_date = fields.Datetime.now() + timedelta(days=1)
        for item in products:
            with picking_form.move_ids.new() as move:
                move.product_id = item
                move.product_uom_qty = quantity
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.filtered(
            lambda ml: ml.product_id in products
        ).quantity = float(quantity)
        return picking

    @patch("requests.request")
    def test_110_transport_uses_tax_exemption_reason(self, mock_request):
        """A standalone transport guide sends the reason configured on its tax."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product(reason="M07")
        picking = self._create_picking(product)

        picking.button_validate()

        self.assertEqual(self._transport_payload(mock_request)["tax_exemption"], "M07")

    @patch("requests.request")
    def test_120_transport_rejects_conflicting_exemption_reasons(self, mock_request):
        """Items with different exemption codes must ship on separate guides."""
        mock_request.side_effect = mock_request_side_effect
        first, _tax = self._create_exempt_product(reason="M01")
        second, _tax = self._create_exempt_product(reason="M07")
        picking = self._create_picking(first, extra_product=second)

        with self.assertRaisesRegex(UserError, "Split this transport document"):
            picking.button_validate()
        mock_request.assert_not_called()

    @patch("requests.request")
    def test_130_delivery_uses_sale_line_tax(self, mock_request):
        """A delivery uses the tax chosen on the sale line, not the product tax."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product(reason="M01")
        _other_product, sale_tax = self._create_exempt_product(reason="M07")
        self.env["stock.quant"]._update_available_quantity(
            product, self.warehouse.lot_stock_id, 1
        )
        sale_order = self._create_sale_order(product, sale_tax)
        sale_order.action_confirm()
        self.assertEqual(len(sale_order.picking_ids), 1, "A delivery should be created")
        delivery = sale_order.picking_ids
        delivery.action_assign()
        delivery.move_line_ids.quantity = 1.0

        delivery.button_validate()

        self.assertEqual(self._transport_payload(mock_request)["tax_exemption"], "M07")

    @patch("requests.request")
    def test_140_delivery_tax_exemption_missing_raises(self, mock_request):
        """A zero-rate chart tax without an exemption code blocks the guide."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product(reason=False)
        picking = self._create_picking(product)

        with self.assertRaisesRegex(UserError, "Set a VAT exemption reason"):
            picking.button_validate()
        mock_request.assert_not_called()

    def test_150_invoice_keeps_sale_line_tax_exemption(self):
        """An invoice from a sale uses the exemption configured on its line tax."""
        product, tax = self._create_exempt_product(reason="M07")
        sale_order = self._create_sale_order(product, tax)
        sale_order.action_confirm()

        self.env["sale.advance.payment.inv"].with_context(
            active_ids=sale_order.ids
        ).create({}).create_invoices()

        invoice = sale_order.invoice_ids
        self.assertEqual(len(invoice), 1)
        self.assertEqual(invoice.invoicexpress_tax_exemption, "M07")

    @patch("requests.request")
    def test_160_cancel_fiscal_document_row_voids_only_that_document(
        self, mock_request
    ):
        """Anular on a fiscal document registry row voids that transport
        document on InvoiceXpress; sibling documents of the same picking
        stay issued."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        picking = self._create_picking(product)
        picking.button_validate()
        document = self.env["l10n_pt.fiscal.document"].search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            limit=1,
        )
        self.assertEqual(document.state, "done")
        # A second issued document on the same picking (e.g. a reissued
        # guide) must survive the row-level annulment.
        sibling = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .create_fiscal_doc(
                {
                    "provider": "invoicexpress",
                    "provider_account": "-",
                    "company_id": self.company.id,
                    "doc_type": "GT",
                    "document_kind": "transport",
                    "doc_remote_id": "99999999",
                    "currency_id": self.company.currency_id.id,
                },
                source=picking,
                backfill=True,
            )
        )

        mock_request.reset_mock()
        document.cancel_reason = "Emitida por engano"
        document.action_cancel_document()

        void_calls = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "PUT" and "change-state.json" in call.args[1]
        ]
        self.assertEqual(len(void_calls), 1)
        self.assertIn(
            f"/transports/{document.doc_remote_id}/change-state.json",
            void_calls[0].args[1],
        )
        # Guide documents cancel with state "canceled" plus a mandatory
        # reason — "annulled" is rejected by the API (CantHandle).
        payload = json.loads(void_calls[0].kwargs["data"])["transport"]
        self.assertEqual(payload["state"], "canceled")
        self.assertEqual(payload["message"], "Emitida por engano")
        document.invalidate_recordset()
        sibling.invalidate_recordset()
        self.assertEqual(document.state, "cancel")
        self.assertEqual(sibling.state, "done")

    @patch("requests.request")
    def test_cancel_guide_refuses_a_different_invoicexpress_account(self, mock_request):
        """A transport row issued under a different InvoiceXpress account
        refuses to cancel remotely; restoring the issuing account — even
        with rotated credentials — lets the annulment through."""
        mock_request.side_effect = mock_request_side_effect
        picking = self._make_outgoing_picking()
        picking.button_validate()
        document = self.env["l10n_pt.fiscal.document"].search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            limit=1,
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
    def test_legacy_guide_verifies_before_cancellation(self, mock_request):
        """A transport guide issued before account tracking refuses to
        cancel until its account is verified: the remote read must
        return the guide's own legal number, and sibling documents of
        the same picking stay untouched."""
        mock_request.side_effect = mock_request_side_effect
        picking = self._make_outgoing_picking()
        picking.button_validate()
        document = self.env["l10n_pt.fiscal.document"].search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            limit=1,
        )
        self.assertEqual(document.document_kind, "transport")
        # A second issued document on the same picking must survive
        # both the verification and the annulment.
        sibling = (
            self.env["l10n_pt.fiscal.document"]
            .sudo()
            .create_fiscal_doc(
                {
                    "provider": "invoicexpress",
                    "provider_account": "-",
                    "company_id": self.company.id,
                    "doc_type": "GT",
                    "document_kind": "transport",
                    "doc_remote_id": "99999999",
                    "currency_id": self.company.currency_id.id,
                },
                source=picking,
                backfill=True,
            )
        )
        # A genuinely old issue carries no account evidence anywhere.
        self._set_fixture_issuing_account(document, "-")
        picking.invoicexpress_issued_account = False
        remote_id = document.doc_remote_id
        doc_name = document.name
        doc_type = document.doc_type
        mock_request.reset_mock()

        with self.assertRaisesRegex(
            UserError, "Verify the issuing InvoiceXpress account"
        ):
            document.action_cancel_document()
        mock_request.assert_not_called()
        self.assertEqual(document.state, "done")

        # A remote guide numbered differently cannot vouch for the
        # issuing account.
        mock_request.side_effect = None
        mock_request.return_value = mock_response(
            {
                "transport": {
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
        self.assertEqual(document.action_open_related_document()["res_id"], picking.id)
        self.assertEqual(document.doc_remote_id, remote_id)
        self.assertEqual(document.name, doc_name)
        self.assertEqual(document.doc_type, doc_type)
        self.assertEqual(document.state, "done")
        mock_request.assert_called_once()
        self.assertEqual(mock_request.call_args[0][0], "GET")
        self.assertIn(f"/transports/{remote_id}.json", mock_request.call_args[0][1])

        document.cancel_reason = "Emitida por engano"
        document.action_cancel_document()
        document.invalidate_recordset()
        sibling.invalidate_recordset()
        self.assertEqual(document.state, "cancel")
        self.assertEqual(sibling.state, "done")
        self.assertEqual(sibling.provider_account, "-")

    @patch("requests.request")
    def test_170_transport_items_include_entire_package_contents(self, mock_request):
        """A customer shipping a full package expects its contents on the guide."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        package = self.env["stock.package"].create({"name": "PACK-1"})
        self.env["stock.quant"]._update_available_quantity(
            product, self.warehouse.lot_stock_id, 2, package_id=package
        )
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        picking_form.scheduled_date = fields.Datetime.now() + timedelta(days=1)
        picking = picking_form.save()
        picking.action_add_entire_packs(package.id)
        picking.action_confirm()
        picking.action_assign()

        picking.button_validate()

        items = self._transport_payload(mock_request)["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["quantity"], 2.0)
        self.assertIn("(PACK-1)", items[0]["description"])

    @patch("requests.request")
    def test_180_transport_items_include_lot_numbers(self, mock_request):
        """A customer shipping tracked products expects the lot numbers
        on the guide lines, so the receiver can check them against the
        physical goods."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        product.tracking = "lot"
        lot = self.env["stock.lot"].create({"name": "LOT-1", "product_id": product.id})
        self.env["stock.quant"]._update_available_quantity(
            product, self.warehouse.lot_stock_id, 1, lot_id=lot
        )
        picking = self._create_picking(product)

        picking.button_validate()

        items = self._transport_payload(mock_request)["items"]
        self.assertEqual(len(items), 1)
        self.assertIn("(Lot: LOT-1)", items[0]["description"])

    @patch("requests.request")
    def test_190_type_override_issues_the_selected_document_type(self, mock_request):
        """A warehouse operator shipping goods back to a supplier needs
        a GR rather than the delivery's derived GT: they change the
        document type on the picking and validation issues a shipping
        (GR) document."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        picking = self._create_picking(product)
        self.assertEqual(picking.l10n_pt_doc_type, "GT")

        picking.l10n_pt_doc_type = "GR"
        picking.button_validate()

        self.assertTrue(picking.l10n_pt_doc_number.startswith("GR "))
        shipped = any(
            call.args[0] == "POST" and call.args[1].endswith("/shippings.json")
            for call in mock_request.call_args_list
        )
        self.assertTrue(shipped, "a shipping document was created remotely")
        transported = any(
            call.args[0] == "POST" and call.args[1].endswith("/transports.json")
            for call in mock_request.call_args_list
        )
        self.assertFalse(transported, "no transport document was created")

    @patch("requests.request")
    def test_200_cleared_type_waives_the_legal_document(self, mock_request):
        """An operator moving goods that need no legal transport
        document clears the type on the picking: validation completes
        without issuing anything, printing gives the plain delivery
        slip, and the explicit issue action explains the type is
        missing rather than silently skipping."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        picking = self._create_picking(product)

        picking.l10n_pt_doc_type = False
        picking.button_validate()

        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.l10n_pt_doc_id)
        created = any(
            call.args[0] == "POST" and call.args[1].endswith((".json",))
            for call in mock_request.call_args_list
            if "/transports.json" in call.args[1]
            or "/shippings.json" in call.args[1]
            or "/devolutions.json" in call.args[1]
        )
        self.assertFalse(created, "no transport document was created remotely")

        picking.action_l10n_pt_print()

        with self.assertRaisesRegex(UserError, "missing the legal document type"):
            picking.action_l10n_pt_issue_document()

    @patch("requests.request")
    def test_210_manual_type_survives_derivation_refreshes(self, mock_request):
        """The operator's type choice is theirs: writing the picking —
        which refreshes the derived fiscal defaults — never reverts a
        manually selected type back to the operation type's pin."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        picking = self._create_picking(product)

        picking.l10n_pt_doc_type = "GR"
        # The write itself already triggered the derivation refresh;
        # reselecting the operation type triggers it once more.
        picking.picking_type_id = self.warehouse.out_type_id

        self.assertEqual(picking.l10n_pt_doc_type, "GR")
        picking.button_validate()
        self.assertTrue(picking.l10n_pt_doc_number.startswith("GR "))

    @patch("requests.request")
    def test_220_type_chosen_at_creation_survives_validation(self, mock_request):
        """An operator creating a delivery picks the document type in
        the creation form itself: the choice is theirs from the start,
        and validating issues the type they chose — the derivation
        never reverts it to the operation type's pin."""
        mock_request.side_effect = mock_request_side_effect
        product, _tax = self._create_exempt_product()
        self.env["stock.quant"]._update_available_quantity(
            product, self.warehouse.lot_stock_id, 1
        )
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        picking_form.scheduled_date = fields.Datetime.now() + timedelta(days=1)
        picking_form.l10n_pt_doc_type = "GR"
        with picking_form.move_ids.new() as move:
            move.product_id = product
            move.product_uom_qty = 1
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.quantity = 1.0

        picking.button_validate()

        self.assertTrue(picking.l10n_pt_doc_number.startswith("GR "))

    def _make_outgoing_picking(self):
        picking_form = Form(self.StockPicking)
        picking_form.partner_id = self.partnerA
        picking_form.picking_type_id = self.warehouse.out_type_id
        picking_form.scheduled_date = fields.Datetime.now() + timedelta(days=1)
        with picking_form.move_ids.new() as move:
            move.product_id = self.productA
            move.product_uom_qty = 1
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.quantity = 1.0
        return picking

    def _register_transport_series(self):
        """The backoffice AT-registers the 2026 série for transport."""
        for seq in invoicexpress_mock._SEQUENCES:
            if seq["id"] == 146090:
                seq["current_transport_validation_code"] = "GTAB1234"

    @patch("requests.request")
    def test_guide_series_pick_sends_the_live_sequence_id(self, mock_request):
        """The warehouse operator picks the 2026 (GT) series on the
        delivery — the transport guide issues numbered on that série's
        registered transport sequence instead of the account default."""
        self._register_transport_series()
        self._sync_mock_series(mock_request)
        picking = self._make_outgoing_picking()
        picking.l10n_pt_doc_series_id = self._get_series("146090:GT")

        picking.button_validate()

        payload = self._transport_payload(mock_request)
        self.assertEqual(payload.get("sequence_id"), 146096)

    @patch("requests.request")
    def test_guide_without_series_uses_the_provider_default(self, mock_request):
        """Series are optional on guides too: validating a delivery
        without a pick issues the transport document carrying no
        series — the InvoiceXpress account default applies."""
        mock_request.side_effect = mock_request_side_effect
        picking = self._make_outgoing_picking()
        self.assertFalse(picking.l10n_pt_doc_series_id)

        picking.button_validate()

        payload = self._transport_payload(mock_request)
        self.assertNotIn("sequence_id", payload)

    @patch("requests.request")
    def test_guide_ineligible_series_blocks_validation(self, mock_request):
        """The picked série loses its transport AT registration in the
        backoffice after the pick. Validating the delivery must fail —
        a silent fallback to the account default would certify the
        goods movement on the wrong series."""
        self._register_transport_series()
        self._sync_mock_series(mock_request)
        picking = self._make_outgoing_picking()
        picking.l10n_pt_doc_series_id = self._get_series("146090:GT")
        for seq in invoicexpress_mock._SEQUENCES:
            if seq["id"] == 146090:
                seq["current_transport_validation_code"] = "N/D"

        with self.assertRaises(UserError):
            picking.button_validate()

        posts = [
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and "transports.json" in call.args[1]
        ]
        self.assertFalse(posts)

    def _transport_payload(self, mock_request):
        call = next(
            call
            for call in mock_request.call_args_list
            if call.args[0] == "POST" and call.args[1].endswith("/transports.json")
        )
        return json.loads(call.kwargs["data"])["transport"]
