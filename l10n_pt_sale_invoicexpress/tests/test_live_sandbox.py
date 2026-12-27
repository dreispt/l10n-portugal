# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from uuid import uuid4

from odoo import Command
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.l10n_pt_account_invoicexpress.tests.sandbox_common import (
    InvoiceXpressSandboxWorkflow,
)


@tagged("-standard", "-at_install", "post_install", "invoicexpress_live_sandbox")
class TestSaleInvoiceXpressLiveSandbox(InvoiceXpressSandboxWorkflow, TransactionCase):
    @mute_logger(
        "odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress",
        "urllib3.connectionpool",
    )
    def test_proforma(self):
        """Issue, download and cancel a pro forma without canceling the order."""
        provider = self._make_sandbox_provider()
        self.env.company.l10n_pt_sale_provider_id = provider
        reference = f"ODOO-SANDBOX-{uuid4().hex}"
        order = self._make_order(reference)
        order.action_confirm()

        def document():
            return self.env["l10n_pt.fiscal.document"].search(
                [("source_model", "=", "sale.order"), ("source_id", "=", order.id)]
            )

        def read_remote(row):
            response = provider._call(order, f"proformas/{row.doc_remote_id}.json")
            remote = response.json()["proforma"]
            self.assertEqual(str(remote["id"]), row.doc_remote_id)
            self.assertEqual(remote["reference"], f"{order.name} / {reference}")
            return remote

        def verify(row, state):
            self.assertEqual(
                row.provider_account, provider.invoicexpress_test_account_name.lower()
            )
            remote = read_remote(row)
            self.assertEqual(f"PF {remote['inverted_sequence_number']}", row.name)
            expected = "final" if state == "done" else "canceled"
            self.assertEqual(remote["status"], expected)

        def fetch_pdf():
            row = document()
            if not row.pdf_attachment_id:
                row.action_l10n_pt_retry_sale_pdf()
            return row.pdf_attachment_id

        def cancel():
            row = document()
            read_remote(row)
            self.env["l10n_pt.sale.fiscal.cancel"].create(
                {"fiscal_document_id": row.id, "reason": "Odoo sandbox issuance test"}
            ).action_confirm()

        self._check_live_document_workflow(
            order,
            provider,
            "commercial",
            "PF",
            issue=order.action_l10n_pt_issue_proforma,
            fetch_pdf=fetch_pdf,
            cancel=cancel,
            verify=verify,
            source_has_pointer=False,
        )
        self.assertEqual(order.state, "sale")

    def _make_order(self, reference):
        partner = self.env["res.partner"].create(
            {
                "name": "Odoo Sandbox Customer",
                "country_id": self.env.ref("base.pt").id,
                "ref": reference,
            }
        )
        product = self.env["product.product"].create(
            {"name": "Odoo Sandbox Service", "type": "service", "list_price": 10}
        )
        tax = self._make_sandbox_tax()
        pricelist = self.env["product.pricelist"].create(
            {"name": "Odoo Sandbox EUR", "currency_id": self.env.ref("base.EUR").id}
        )
        return self.env["sale.order"].create(
            {
                "partner_id": partner.id,
                "client_order_ref": reference,
                "pricelist_id": pricelist.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_uom_qty": 1,
                            "price_unit": 10,
                            "tax_ids": [Command.set(tax.ids)],
                        }
                    )
                ],
            }
        )
