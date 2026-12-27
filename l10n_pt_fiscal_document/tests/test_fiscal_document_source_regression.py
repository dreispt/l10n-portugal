# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.addons.base.tests.common import BaseCommon


class TestFiscalDocumentSourceRegression(BaseCommon):
    def test_unlinked_import_cannot_claim_a_source_through_access_fields(self):
        """Only the source reference may establish a document's source identity."""
        document = self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
            {
                "provider": "fake",
                "provider_account": "-",
                "doc_type": "FT",
                "document_kind": "invoice",
                "doc_remote_id": "independent-source",
                "source_model": "account.move",
                "source_id": 1,
            },
            backfill=True,
        )
        self.assertFalse(document.source_model)
        self.assertFalse(document.source_id)

    def test_import_ignores_explicit_related_ref(self):
        """An import without a source stays unlinked and leaves its input intact."""
        registry = self.env["l10n_pt.fiscal.document"]
        vals = {
            "provider": "fake",
            "provider_account": "-",
            "doc_type": "FT",
            "document_kind": "invoice",
            "doc_remote_id": "explicit-link",
        }
        vals["related_ref"] = "account.payment,1"
        original_vals = vals.copy()
        document = registry.create_fiscal_doc(vals, backfill=True)
        self.assertFalse(document.source_model)
        self.assertEqual(document.company_id, self.env.company)
        self.assertEqual(registry.create_fiscal_doc(vals, backfill=True), document)
        self.assertEqual(vals, original_vals)

    def test_import_requires_an_explicit_issuing_account(self):
        """An import must explicitly identify its account or mark it unknown."""
        registry = self.env["l10n_pt.fiscal.document"]
        vals = {
            "provider": "fake",
            "doc_type": "FT",
            "document_kind": "invoice",
            "doc_remote_id": "legacy-account-input",
        }
        with self.assertRaisesRegex(KeyError, "provider_account"):
            registry.create_fiscal_doc(vals, backfill=True)
        document = registry.create_fiscal_doc(
            dict(vals, provider_account="-"), backfill=True
        )
        self.assertEqual(document.provider_account, "-")
