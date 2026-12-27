# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from uuid import uuid4

from odoo import Command, fields
from odoo.tests import Form, TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.l10n_pt_account_invoicexpress.tests.sandbox_common import (
    InvoiceXpressSandboxWorkflow,
)


@tagged("-standard", "-at_install", "post_install", "invoicexpress_live_sandbox")
class TestStockInvoiceXpressLiveSandbox(InvoiceXpressSandboxWorkflow, TransactionCase):
    @mute_logger(
        "odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress",
        "urllib3.connectionpool",
    )
    def test_delivery_guide(self):
        """Validate a delivery, download its guide and cancel only the guide."""
        provider = self._make_sandbox_provider(cooldown=60)
        reference = f"ODOO-SANDBOX-{uuid4().hex}"
        picking = self._make_delivery(provider, reference)

        def read_remote():
            remote_id = str(picking.l10n_pt_doc_id)
            response = provider._call(
                picking.picking_type_id, f"transports/{remote_id}.json"
            )
            remote = response.json()["transport"]
            self.assertEqual(str(remote["id"]), remote_id)
            self.assertEqual(remote["reference"], reference)
            return remote

        def verify(row, state):
            self.assertEqual(
                row.provider_account, provider.invoicexpress_test_account_name.lower()
            )
            remote = read_remote()
            self.assertEqual(f"GT {remote['inverted_sequence_number']}", row.name)
            expected = "final" if state == "done" else "canceled"
            self.assertEqual(remote["status"], expected)

        def cancel():
            read_remote()
            picking.with_context(
                l10n_pt_doc_cancel_reason="Odoo sandbox issuance test"
            ).action_l10n_pt_cancel_documents()

        self._check_live_document_workflow(
            picking,
            provider,
            "transport",
            "GT",
            issue=picking.button_validate,
            fetch_pdf=picking._l10n_pt_ensure_document_pdf,
            cancel=cancel,
            verify=verify,
        )
        self.assertEqual(picking.state, "done")

    def _make_delivery(self, provider, reference):
        company = self.env.company
        country = self.env.ref("base.pt")
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        self.assertTrue(warehouse, "The test company needs a warehouse.")
        warehouse.partner_id.write(
            {
                "street": "Rua da Fabrica, 10",
                "city": "Porto",
                "zip": "4000-001",
                "country_id": country.id,
            }
        )
        warehouse.out_type_id.write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "l10n_pt_doc_type": "GT",
                "l10n_pt_doc_series_id": False,
            }
        )
        partner = self.env["res.partner"].create(
            {
                "name": "Odoo Sandbox Receiver",
                "ref": reference,
                "street": "Rua do Ouro, 1",
                "city": "Porto",
                "zip": "4000-055",
                "country_id": country.id,
            }
        )
        tax = self._make_sandbox_tax()
        product = self.env["product.product"].create(
            {
                "name": "Odoo Sandbox Goods",
                "is_storable": True,
                "taxes_id": [Command.set(tax.ids)],
            }
        )
        self.env["stock.quant"]._update_available_quantity(
            product, warehouse.lot_stock_id, 1
        )
        picking_form = Form(self.env["stock.picking"])
        picking_form.partner_id = partner
        picking_form.picking_type_id = warehouse.out_type_id
        picking_form.origin = reference
        picking_form.scheduled_date = fields.Datetime.add(fields.Datetime.now(), days=1)
        with picking_form.move_ids.new() as move:
            move.product_id = product
            move.product_uom_qty = 1
        picking = picking_form.save()
        picking.l10n_pt_doc_date = picking.scheduled_date
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.quantity = 1
        return picking
