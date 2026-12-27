# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.addons.l10n_pt_account_fiscal_provider.tests.common import (
    FiscalDocumentWorkflow,
)


class SaleFiscalWorkflow(FiscalDocumentWorkflow):
    def _check_proforma_workflow(self, order, provider, doc_type="PF"):
        order.action_confirm()
        order.action_l10n_pt_issue_proforma()
        row = self._assert_issued_fiscal_row(order, provider, "commercial", doc_type)
        self.env["l10n_pt.sale.fiscal.cancel"].create(
            {
                "fiscal_document_id": row.id,
                "reason": "Customer requested different terms",
            }
        ).action_confirm()
        self.assertEqual(row.state, "cancel")
        self.assertEqual(order.state, "sale")
