# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.addons.l10n_pt_fiscal_provider.tests.common import (
    FiscalDocumentWorkflow,
)


class StockFiscalWorkflow(FiscalDocumentWorkflow):
    def _check_delivery_workflow(self, picking, provider, doc_type):
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        first = self._assert_issued_fiscal_row(picking, provider, "transport", doc_type)
        self._assert_fiscal_source_identity(picking, first)

        picking.action_l10n_pt_issue_document()
        rows = self.env["l10n_pt.fiscal.document"].search(
            [
                ("source_model", "=", "stock.picking"),
                ("source_id", "=", picking.id),
            ]
        )
        self.assertEqual(len(rows), 2)
        self.assertIn(first, rows)
        second = rows - first
        self.assertEqual(second.provider, provider.code)
        self.assertEqual(second.doc_type, doc_type)
        self.assertEqual(second.state, "done")
        self.assertNotEqual(second.doc_remote_id, first.doc_remote_id)
        self.assertNotEqual(second.name, first.name)
        self._assert_fiscal_source_identity(picking, second)

        picking.action_l10n_pt_cancel_documents()
        self.assertEqual(picking.state, "done")
        self.assertEqual(rows.mapped("state"), ["cancel", "cancel"])
