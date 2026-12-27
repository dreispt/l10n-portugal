# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import os


class FiscalDocumentWorkflow:
    def _require_live_sandbox(self, *variables):
        values = [os.environ.get(name) for name in variables]
        if not all(values):
            missing = ", ".join(
                name for name, value in zip(variables, values, strict=True) if not value
            )
            self.fail(f"Missing sandbox configuration: {missing}")
        return values

    def _check_live_document_workflow(
        self,
        source,
        provider,
        kind,
        doc_type,
        *,
        issue,
        fetch_pdf,
        cancel,
        verify,
        after_pdf=None,
        source_has_pointer=True,
    ):
        self.assertEqual(provider.mode, "test")
        if source_has_pointer:
            self.assertFalse(source.l10n_pt_doc_id)
        domain = [("source_model", "=", source._name), ("source_id", "=", source.id)]
        registry = self.env["l10n_pt.fiscal.document"]
        self.assertFalse(registry.search_count(domain))
        try:
            issue()
            row = self._assert_issued_fiscal_row(source, provider, kind, doc_type)
            self.assertEqual(row._get_source_record(), source)
            if source_has_pointer:
                self._assert_fiscal_source_identity(source, row)
            verify(row, "done")
            attachment = provider._l10n_pt_retry_pdf_operation(
                fetch_pdf, raise_pending=True
            )
            self.assertEqual(row.pdf_attachment_id, attachment)
            self.assertTrue(bytes(attachment.raw).startswith(b"%PDF-"))
            if after_pdf is not None:
                after_pdf()
        finally:
            if (source_has_pointer and source.l10n_pt_doc_id) or registry.search_count(
                domain
            ):
                cancel()
        self.assertEqual(row.state, "cancel")
        if source_has_pointer:
            self._assert_fiscal_source_identity(source, row)
        verify(row, "cancel")

    def _assert_issued_fiscal_row(self, source, provider, kind, doc_type):
        rows = self.env["l10n_pt.fiscal.document"].search(
            [
                ("source_model", "=", source._name),
                ("source_id", "=", source.id),
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.provider, provider.code)
        self.assertEqual(rows.company_id, source.company_id)
        self.assertEqual(rows.document_kind, kind)
        self.assertEqual(rows.doc_type, doc_type)
        self.assertEqual(rows.state, "done")
        self.assertTrue(rows.doc_remote_id)
        self.assertTrue(rows.name)
        return rows

    def _assert_fiscal_source_identity(self, source, row):
        self.assertEqual(str(source.l10n_pt_doc_id), row.doc_remote_id)
        self.assertEqual(source.l10n_pt_doc_number, row.name)
