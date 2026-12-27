# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from contextlib import ExitStack, contextmanager
from io import BytesIO
from unittest.mock import Mock, patch

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import common, new_test_user, tagged
from odoo.tools.pdf import PdfFileWriter

from odoo.addons.l10n_pt_fiscal_provider.exceptions import (
    L10nPtPdfPendingError,
)

PROVIDER_CODE = "fake"
FAKE_SELECTION = {PROVIDER_CODE: "Fake Provider"}


@tagged("post_install", "-at_install")
class TestStockFiscalProvider(common.TransactionCase):
    """Operation types hold the fiscal configuration (provider, document
    type, series pin) that pickings snapshot — the stock counterpart of
    the account journal rules."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fiscal_documents = cls.env["l10n_pt.fiscal.document"].sudo()
        provider_model = cls.env["l10n_pt.fiscal.provider"].__class__
        with patch.dict(provider_model._fields["code"]._selection, FAKE_SELECTION):
            cls.provider = cls.env["l10n_pt.fiscal.provider"].create(
                {"code": PROVIDER_CODE, "name": "Fake Provider"}
            )
        cls.company = cls.env.company
        cls.company.account_fiscal_country_id = cls.env.ref("base.pt")
        # Without a report layout the first print returns the layout
        # configurator instead of the report action.
        cls.company.external_report_layout_id = cls.env.ref(
            "web.external_layout_standard"
        )
        cls.picking_type = cls.env["stock.picking.type"].search(
            [("code", "=", "incoming"), ("company_id", "=", cls.company.id)],
            limit=1,
        )
        if not cls.picking_type:
            raise common.SkipTest("No incoming operation type available")

    @contextmanager
    def _provider_patch(self, stub=None, *, run_cancel_template=False):
        """Stub the provider, optionally keeping framework cancellation real."""
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        stub = stub or Mock()
        stub._is_available.return_value = True
        stub._get_document_type.return_value = "GT"
        stub._supports_document_series.return_value = False
        stub._get_fiscal_document_pdf.return_value = None
        contract_methods = (
            "_is_available",
            "_get_document_type",
            "_create_fiscal_document",
            "_check_document_before_issue",
            "_get_fiscal_document_pdf",
            "_supports_document_series",
            "_sync_document_series",
        )
        if run_cancel_template:
            stub._annul_unregistered_document.return_value = None
            contract_methods += (
                "_cancel_fiscal_document_row",
                "_annul_unregistered_document",
            )
        else:
            contract_methods += ("_cancel_fiscal_document",)
        patches = [
            patch.object(
                provider_model, "_provider_codes", return_value=[PROVIDER_CODE]
            ),
            # Selection fields validate writes against ``_selection``;
            # registering a fake code needs it whitelisted for the test.
            patch.dict(provider_model._fields["code"]._selection, FAKE_SELECTION),
        ]
        patches += [
            patch.object(
                provider_model,
                method,
                lambda self_, *args, _method=method, **kwargs: getattr(stub, _method)(
                    *args, **kwargs
                ),
            )
            for method in contract_methods
        ]
        with ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            yield self.provider, stub

    def _configure_type(self, doc_type="GT", series=None):
        vals = {
            "l10n_pt_doc_provider_id": self.provider.id,
            "l10n_pt_doc_type": doc_type,
        }
        if series:
            vals["l10n_pt_doc_series_id"] = series.id
        self.picking_type.write(vals)

    def _series(self, doc_type, remote_code=None):
        return self.env["l10n_pt.fiscal.series"].create(
            {
                "provider_id": self.provider.id,
                "company_id": self.company.id,
                "remote_code": remote_code or f"{doc_type}-remote",
                "code": f"{doc_type}2026A",
                "doc_type": doc_type,
                "name": f"{doc_type} series",
            }
        )

    def _picking(self):
        product = self.env["product.product"].create(
            {"name": "Fiscal Test Product", "is_storable": True}
        )
        picking_type = self.picking_type
        src_location = picking_type.default_location_src_id.id
        dest_location = picking_type.default_location_dest_id.id
        return self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "partner_id": self.env["res.partner"]
                .create({"name": "Fiscal Test Partner"})
                .id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": product.id,
                            "product_uom_qty": 1,
                            "location_id": src_location,
                            "location_dest_id": dest_location,
                        },
                    )
                ],
            }
        )

    def _make_pdf(self):
        """Return the bytes of a valid one-page blank PDF."""
        buffer = BytesIO()
        writer = PdfFileWriter()
        writer.add_blank_page(200, 200)
        writer.write(buffer)
        return buffer.getvalue()

    @contextmanager
    def _issued_picking(self, pdf, remote_id="remote-gt-pdf"):
        """Yield ``(picking, stub, document)`` for a validated picking
        whose provider issued a transport document."""
        stub = Mock()

        def fake_create(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": remote_id,
                    "name": "GT 2026A/9",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document(remote_id, "GT 2026A/9")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            # _provider_patch defaults the PDF fetch to None; the
            # issuance sync below needs the provider's bytes.
            stub._get_fiscal_document_pdf.return_value = pdf
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
            picking.invalidate_recordset()
            document = self.fiscal_documents.search(
                [
                    ("source_model", "=", "stock.picking"),
                    ("source_id", "=", picking.id),
                ],
                limit=1,
            )
            yield picking, stub, document

    def _issue_second_guide(self, picking, stub):
        """Issue a deliberate second guide on ``picking`` and return its
        registry row."""

        def fake_create_again(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": "remote-gt-pdf-2",
                    "name": "GT 2026A/10",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document(
                "remote-gt-pdf-2", "GT 2026A/10", additional=True
            )

        stub._create_fiscal_document.side_effect = fake_create_again
        picking.action_l10n_pt_issue_document()
        picking.invalidate_recordset()
        return self.fiscal_documents.search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            order="id desc",
            limit=1,
        )

    def _registering_stub(self, result):
        """Provider stub whose issuance registers ``result`` as a minimal
        provider result, the way an adapter reports one issued guide."""
        stub = Mock()

        def fake_create(document):
            document._l10n_pt_record_issued_transport(
                PROVIDER_CODE,
                "-",
                result.get("doc_type"),
                result.get("doc_remote_id"),
                result.get("name"),
            )
            document._l10n_pt_store_document(
                result.get("doc_remote_id"), result.get("name") or "GT 2026A/1"
            )

        stub._create_fiscal_document.side_effect = fake_create
        return stub

    def _validate_picking(self, stub, context=None):
        """Validate a fresh picking issued through ``stub`` and return it."""
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            if context:
                picking = picking.with_context(**context)
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
        return picking

    def tearDown(self):
        self.picking_type.write(
            {
                "l10n_pt_doc_series_id": False,
                "l10n_pt_doc_type": False,
                "l10n_pt_doc_provider_id": False,
            }
        )
        super().tearDown()

    def test_operation_type_requires_doc_type_with_provider(self):
        """A provider without a document type is ambiguous; a document
        type without a provider does nothing — both are rejected."""
        with self.assertRaises(UserError):
            self.picking_type.l10n_pt_doc_provider_id = self.provider
        with self.assertRaises(UserError):
            self.picking_type.l10n_pt_doc_type = "GT"

    def test_clearing_provider_clears_type_and_series(self):
        """The form hides the document type and series once the provider
        is cleared but keeps their values; saving must clear them too,
        or the pairing constraint would reject the write."""
        series = self._series("GT")
        self._configure_type(series=series)
        self.picking_type.write(
            {
                "l10n_pt_doc_provider_id": False,
                "l10n_pt_doc_type": "GT",
                "l10n_pt_doc_series_id": series.id,
            }
        )
        self.assertFalse(self.picking_type.l10n_pt_doc_provider_id)
        self.assertFalse(self.picking_type.l10n_pt_doc_type)
        self.assertFalse(self.picking_type.l10n_pt_doc_series_id)

    def test_operation_type_series_pin_serves_own_doc_type(self):
        """The pinned series only resolves for the document type the
        operation type issues."""
        gt_series = self._series("GT")
        self._series("GR", remote_code="GR-remote")
        self._configure_type(doc_type="GT", series=gt_series)
        self.assertEqual(self.picking_type._l10n_pt_doc_series("GT"), gt_series)
        self.assertFalse(self.picking_type._l10n_pt_doc_series("GR"))
        self.assertFalse(self.picking_type._l10n_pt_doc_series("FT"))

    def test_operation_type_provider_requires_pt_company(self):
        """Providers only apply to Portuguese companies."""
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        with patch.dict(
            provider_model._fields["code"]._selection,
            FAKE_SELECTION | {"fake2": "Fake Provider 2"},
        ):
            other_provider = self.env["l10n_pt.fiscal.provider"].create(
                {"code": "fake2", "name": "Fake Provider 2"}
            )
        self._configure_type()
        fiscal_country = self.company.account_fiscal_country_id
        self.company.account_fiscal_country_id = self.env.ref("base.us")
        try:
            with self.assertRaises(UserError):
                self.picking_type.write({"l10n_pt_doc_provider_id": other_provider.id})
        finally:
            self.company.account_fiscal_country_id = fiscal_country

    def test_legal_document_number_is_listable_and_searchable(self):
        """Warehouse users can show the last guide number on transfers
        and find a transfer by typing that number in the search box."""
        picking_model = self.env["stock.picking"]
        list_view = picking_model.get_views(
            [(self.env.ref("stock.vpicktree").id, "list")]
        )["views"]["list"]
        list_nodes = etree.fromstring(list_view["arch"]).xpath(
            "//list/field[@name='l10n_pt_doc_number']"
        )
        self.assertEqual(len(list_nodes), 1)
        self.assertEqual(list_nodes[0].get("optional"), "hide")

        search_view = picking_model.get_views(
            [(self.env.ref("stock.view_picking_internal_search").id, "search")]
        )["views"]["search"]
        search_nodes = etree.fromstring(search_view["arch"]).xpath(
            "//search/field[@name='l10n_pt_doc_number']"
        )
        self.assertEqual(len(search_nodes), 1)

    def test_picking_snapshots_operation_type_provider(self):
        """A new picking copies the provider configured on its
        operation type."""
        with self._provider_patch():
            self._configure_type()
            picking = self._picking()
        self.assertEqual(picking.l10n_pt_doc_provider_id, self.provider)

    def test_picking_series_pin_resolves_from_operation_type(self):
        """The operation type's series pin resolves through the picking's
        fiscal series source."""
        gt_series = self._series("GT")
        self._configure_type(doc_type="GT", series=gt_series)
        picking = self._picking()
        self.assertEqual(picking._l10n_pt_doc_series_for("GT"), gt_series)

    def test_series_sync_covers_operation_types(self):
        """Series sync gathers providers from journals and operation
        types alike."""
        with self._provider_patch():
            self._configure_type()
            providers = self.env[
                "l10n_pt.fiscal.series"
            ]._l10n_pt_series_sync_providers()
        self.assertIn(self.provider, providers)

    def test_picking_with_fiscal_document_cannot_be_deleted(self):
        """A picking linked to a fiscal document stays undeletable —
        the registry is an audit trail."""
        picking = self._picking()
        self.fiscal_documents.create_fiscal_doc(
            {
                "provider": PROVIDER_CODE,
                "provider_account": "-",
                "company_id": self.company.id,
                "doc_type": "GT",
                "document_kind": "transport",
                "doc_remote_id": f"gt-{picking.id}",
                "currency_id": self.company.currency_id.id,
            },
            source=picking,
            backfill=True,
        )
        with self.assertRaises(UserError):
            picking.unlink()

    def test_validate_issues_transport_document(self):
        """Validating a picking on a provider-enabled operation type
        issues the legal document and stores its identity."""
        stub = Mock()

        def fake_create(document):
            document._l10n_pt_store_document("remote-gt-1", "GT 2026A/1")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.invalidate_recordset()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.l10n_pt_doc_id, "remote-gt-1")
        self.assertEqual(picking.l10n_pt_doc_number, "GT 2026A/1")
        self.assertTrue(
            picking.message_ids.filtered(
                lambda message: "GT 2026A/1" in (message.body or "")
            )
        )

    def test_additional_issue_moves_number_to_newest_guide(self):
        """A delivery needing a second guide shows the newest guide
        number while the registry keeps both issued documents."""
        pdf = self._make_pdf()
        with self._issued_picking(pdf) as (picking, stub, _first_document):
            self.assertEqual(picking.l10n_pt_doc_number, "GT 2026A/9")

            def fake_create_again(document):
                self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                    {
                        "provider": PROVIDER_CODE,
                        "provider_account": "-",
                        "doc_type": "GT",
                        "doc_remote_id": "remote-gt-pdf-2",
                        "name": "GT 2026A/10",
                        "document_kind": "transport",
                    },
                    source=document,
                )
                document._l10n_pt_store_document(
                    "remote-gt-pdf-2", "GT 2026A/10", additional=True
                )

            stub._create_fiscal_document.side_effect = fake_create_again
            picking.action_l10n_pt_issue_document()
            picking.invalidate_recordset()

        self.assertEqual(picking.l10n_pt_doc_id, "remote-gt-pdf-2")
        self.assertEqual(picking.l10n_pt_doc_number, "GT 2026A/10")
        documents = self.fiscal_documents.search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)]
        )
        self.assertEqual(len(documents), 2)

    def test_validate_posts_chatter_note_with_pdf(self):
        """The issuance note on the chatter carries the provider PDF."""
        pdf = self._make_pdf()
        with self._issued_picking(pdf) as (picking, _stub, document):
            self.assertTrue(document.pdf_attachment_id)
            note = picking.message_ids.filtered(
                lambda message: "GT 2026A/9" in (message.body or "")
            )[:1]
            self.assertTrue(note)
            self.assertEqual(note.subtype_id, self.env.ref("mail.mt_note"))
            self.assertIn(document.pdf_attachment_id, note.attachment_ids)

    def test_validate_retries_a_pending_pdf(self):
        """A provider still rendering the PDF is retried until ready."""
        self.env = self.env(context=dict(self.env.context, l10n_pt_pdf_retry_delay=0))
        pdf = self._make_pdf()
        stub = Mock()

        def fake_create(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": "remote-gt-pending",
                    "name": "GT 2026A/3",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document("remote-gt-pending", "GT 2026A/3")

        stub._create_fiscal_document.side_effect = fake_create
        attempts = []

        def pending_then_ready(document):
            attempts.append(1)
            if len(attempts) < 3:
                raise L10nPtPdfPendingError(self.env._("still being generated"))
            return pdf

        stub._get_fiscal_document_pdf.side_effect = pending_then_ready
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
        document = self.fiscal_documents.search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            limit=1,
        )
        self.assertEqual(len(attempts), 3)
        self.assertTrue(document.pdf_attachment_id)
        note = picking.message_ids.filtered(
            lambda message: "GT 2026A/3" in (message.body or "")
        )[:1]
        self.assertIn(document.pdf_attachment_id, note.attachment_ids)

    def test_validate_does_not_retry_a_permanent_pdf_error(self):
        """A permanent provider error is not repeated as a rendering delay."""
        self.env = self.env(context=dict(self.env.context, l10n_pt_pdf_retry_delay=0))
        stub = Mock()

        def fake_create(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": "remote-gt-error",
                    "name": "GT 2026A/4",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document("remote-gt-error", "GT 2026A/4")

        stub._create_fiscal_document.side_effect = fake_create
        attempts = []

        def permanent_error(document):
            attempts.append(1)
            raise UserError(self.env._("The provider rejected this document."))

        stub._get_fiscal_document_pdf.side_effect = permanent_error
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()

        self.assertEqual(picking.state, "done")
        self.assertEqual(len(attempts), 1)
        document = self.fiscal_documents.search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            limit=1,
        )
        self.assertFalse(document.pdf_attachment_id)

    def test_validate_registers_a_guide_from_a_minimal_result(self):
        """The warehouse validates a delivery and the provider answers with
        just its document id and number; the audit row still carries the
        picking's company, currency, transport kind and source link."""
        stub = self._registering_stub(
            {"doc_type": "GT", "doc_remote_id": "remote-gt-min", "name": "GT 2026A/7"}
        )
        picking = self._validate_picking(stub)

        document = self.fiscal_documents.search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            limit=1,
        )
        self.assertEqual(document.company_id, self.company)
        self.assertEqual(document.currency_id, self.company.currency_id)
        self.assertEqual(document.document_kind, "transport")
        self.assertEqual(document.doc_type, "GT")
        self.assertEqual(document.name, "GT 2026A/7")
        self.assertEqual(document.state, "done")

    def test_warehouse_user_can_open_transfer_fiscal_history(self):
        """Warehouse staff can open an issued guide without accounting access."""
        warehouse_user = new_test_user(
            self.env,
            login="stock_fiscal_history_user",
            groups="stock.group_stock_user",
            company_id=self.company.id,
        )
        with self._issued_picking(self._make_pdf()) as (picking, _stub, document):
            action = picking.with_user(
                warehouse_user
            ).action_view_l10n_pt_fiscal_documents()
            documents = self.fiscal_documents.with_user(warehouse_user)
            self.assertEqual(documents.search(action["domain"]).ids, document.ids)

    def test_validate_rejects_a_result_without_a_remote_id(self):
        """A provider that confirms issuance but cannot name the remote
        document leaves nothing correlatable: the user is told instead of
        the audit trail silently losing the document."""
        stub = self._registering_stub({"doc_type": "GT", "name": "GT 2026A/8"})
        with self.assertRaisesRegex(UserError, "remote"):
            self._validate_picking(stub)

    def test_validate_rejects_a_result_without_a_document_number(self):
        """An issued guide without its legal number is not a partial
        success: the user is told rather than an unnumbered audit row
        being written."""
        stub = self._registering_stub(
            {"doc_type": "GT", "doc_remote_id": "remote-gt-nonum"}
        )
        with self.assertRaisesRegex(UserError, "number"):
            self._validate_picking(stub)

    def test_validate_rejects_a_misclassified_document_type(self):
        """A miswired adapter reporting an invoice type on a transport
        issuance is stopped instead of filing the guide under the wrong
        legal family."""
        stub = self._registering_stub(
            {"doc_type": "FT", "doc_remote_id": "remote-ft-wrong", "name": "FT 2026A/1"}
        )
        with self.assertRaisesRegex(UserError, "transport"):
            self._validate_picking(stub)

    def test_validate_never_leaks_context_defaults_into_the_registry(self):
        """A user validating deliveries with default values in context —
        as the web client often does — never sees those defaults bleed
        into the audit row."""
        stub = self._registering_stub(
            {"doc_type": "GT", "doc_remote_id": "remote-gt-ctx", "name": "GT 2026A/9"}
        )
        picking = self._validate_picking(stub, context={"default_environment": "test"})

        document = self.fiscal_documents.search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)],
            limit=1,
        )
        self.assertTrue(document)
        self.assertFalse(document.environment)

    def test_validate_rejects_a_replay_linked_to_another_source(self):
        """A provider answering with the document id of another picking's
        guide cannot hijack that audit row: the user is told instead of
        the row silently serving two sources."""
        other = self._picking()
        self.fiscal_documents.create_fiscal_doc(
            {
                "provider": PROVIDER_CODE,
                "provider_account": "-",
                "company_id": self.company.id,
                "doc_type": "GT",
                "document_kind": "transport",
                "doc_remote_id": "remote-gt-shared",
                "currency_id": self.company.currency_id.id,
            },
            source=other,
            backfill=True,
        )
        stub = self._registering_stub(
            {
                "doc_type": "GT",
                "doc_remote_id": "remote-gt-shared",
                "name": "GT 2026A/9",
            }
        )
        with self.assertRaisesRegex(UserError, "another"):
            self._validate_picking(stub)

    def test_validate_reports_a_registry_write_failure(self):
        """Validation cannot succeed if the issued guide cannot be recorded."""
        stub = self._registering_stub(
            {
                "doc_type": "GT",
                "doc_remote_id": "remote-gt-dbfail",
                "name": "GT 2026A/9",
            }
        )
        registry_model = self.env["l10n_pt.fiscal.document"].__class__
        with (
            patch.object(
                registry_model, "create", side_effect=RuntimeError("database is gone")
            ),
            self.assertRaisesRegex(RuntimeError, "database is gone"),
        ):
            self._validate_picking(stub)

    def test_validate_reports_a_pdf_attachment_write_failure(self):
        """A downloaded guide is not optional when its attachment cannot be saved."""
        stub = self._registering_stub(
            {
                "doc_type": "GT",
                "doc_remote_id": "remote-gt-pdf-write",
                "name": "GT 2026A/9",
            }
        )
        pdf = self._make_pdf()
        stub._get_fiscal_document_pdf.side_effect = lambda _document: pdf
        with (
            patch.object(
                type(self.fiscal_documents),
                "_create_pdf_attachment",
                side_effect=RuntimeError("could not save attachment"),
            ),
            self.assertRaisesRegex(RuntimeError, "could not save attachment"),
        ):
            self._validate_picking(stub)

    def test_validate_issues_when_type_configured_after_confirm(self):
        """A picking created and confirmed before the operation type
        was configured still picks up the fiscal setup and issues on
        validation."""
        stub = Mock()

        def fake_create(document):
            document._l10n_pt_store_document("remote-gt-2", "GT 2026A/2")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            picking = self._picking()
            picking.action_confirm()
            self._configure_type()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.l10n_pt_doc_provider_id, self.provider)
        self.assertEqual(picking.l10n_pt_doc_id, "remote-gt-2")

    def test_print_serves_stored_provider_pdf(self):
        """Print on an issued delivery returns the certified PDF stored
        at issuance — no second provider call, no native re-render."""
        pdf = self._make_pdf()
        with self._issued_picking(pdf) as (picking, stub, document):
            document.invalidate_recordset()
            self.assertTrue(document.pdf_attachment_id)
            self.assertEqual(bytes(document.pdf_attachment_id.raw), pdf)
            # The PDF is attached to the picking itself.
            self.assertEqual(document.pdf_attachment_id.res_model, "stock.picking")
            self.assertEqual(document.pdf_attachment_id.res_id, picking.id)
            stub._get_fiscal_document_pdf.reset_mock()
            content, report_type = (
                self.env["ir.actions.report"]
                .with_context(force_report_rendering=True)
                ._render_qweb_pdf("stock.action_report_delivery", picking.ids)
            )
            self.assertEqual(content, pdf)
            self.assertEqual(report_type, "pdf")
            stub._get_fiscal_document_pdf.assert_not_called()

    def test_print_fetches_pdf_on_demand(self):
        """When issuance could not store the PDF, Print downloads it
        from the provider and stores it for the next print."""
        pdf = self._make_pdf()
        stub = Mock()
        stub._get_fiscal_document_pdf.side_effect = [None, pdf]

        def fake_create(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": "remote-gt-lazy",
                    "name": "GT 2026A/10",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document("remote-gt-lazy", "GT 2026A/10")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
            picking.invalidate_recordset()
            document = self.fiscal_documents.search(
                [
                    ("source_model", "=", "stock.picking"),
                    ("source_id", "=", picking.id),
                ],
                limit=1,
            )
            self.assertFalse(document.pdf_attachment_id)
            # First call (issuance sync) got nothing; Print retries.
            action = picking.action_l10n_pt_print()
            self.assertEqual(action["type"], "ir.actions.report")
            document.invalidate_recordset()
            self.assertTrue(document.pdf_attachment_id)
            self.assertEqual(bytes(document.pdf_attachment_id.raw), pdf)
            # The next print reuses the stored PDF.
            stub._get_fiscal_document_pdf.reset_mock()
            picking.action_l10n_pt_print()
            stub._get_fiscal_document_pdf.assert_not_called()

    def test_print_without_provider_pdf_keeps_native_slip(self):
        """Print still produces the delivery slip when the provider
        PDF cannot be fetched — it is marked uncertified, not blocked."""
        with self._issued_picking(None) as (picking, _stub, document):
            document.invalidate_recordset()
            self.assertFalse(document.pdf_attachment_id)
            action = picking.action_l10n_pt_print()
            self.assertEqual(action["type"], "ir.actions.report")
            document.invalidate_recordset()
            self.assertFalse(document.pdf_attachment_id)

    def test_manual_policy_validate_does_not_issue_and_print_blocks(self):
        """Manual guide policy: validation does not issue, printing is
        blocked until the explicit action issues the document."""
        self.provider.guide_policy = "manual"
        stub = Mock()

        def fake_create(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": "remote-gt-manual",
                    "name": "GT 2026A/11",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document("remote-gt-manual", "GT 2026A/11")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
            picking.invalidate_recordset()
            self.assertFalse(picking.l10n_pt_doc_id)
            stub._create_fiscal_document.assert_not_called()

            with self.assertRaisesRegex(UserError, "Issue Legal Document"):
                picking.action_l10n_pt_print()

            picking.action_l10n_pt_issue_document()
            picking.invalidate_recordset()
            self.assertTrue(picking.l10n_pt_doc_id)

            action = picking.action_l10n_pt_print()
            self.assertEqual(action["type"], "ir.actions.report")

    def test_on_print_policy_issues_at_print_time(self):
        """On Print guide policy: validation does not issue; the first
        print of the validated delivery issues best-effort."""
        self.provider.guide_policy = "on_print"
        stub = Mock()

        def fake_create(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": "remote-gt-onprint",
                    "name": "GT 2026A/12",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document("remote-gt-onprint", "GT 2026A/12")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
            picking.invalidate_recordset()
            self.assertFalse(picking.l10n_pt_doc_id)

            action = picking.action_l10n_pt_print()
            self.assertEqual(action["type"], "ir.actions.report")
            picking.invalidate_recordset()
            self.assertTrue(picking.l10n_pt_doc_id)

    def test_on_print_failure_still_prints_the_slip(self):
        """On Print guide policy: a failed issuance never blocks the
        printout, which falls back to the uncertified slip."""
        self.provider.guide_policy = "on_print"
        stub = Mock()
        stub._create_fiscal_document.side_effect = UserError("provider down")
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()

            action = picking.action_l10n_pt_print()
            self.assertEqual(action["type"], "ir.actions.report")
            picking.invalidate_recordset()
            self.assertFalse(picking.l10n_pt_doc_id)

    def test_cancel_voids_every_issued_guide_through_the_row_hook(self):
        """A delivery with two issued guides voids each remote document
        once and mirrors both registry rows — the provider only knows
        how to annul a single document."""
        pdf = self._make_pdf()
        with self._issued_picking(pdf) as (picking, stub, first):
            second = self._issue_second_guide(picking, stub)

        voided = []

        def annul_row(row):
            voided.append(row.doc_remote_id)
            row._record_cancellation()

        with self._provider_patch(run_cancel_template=True) as (_provider, stub):
            stub._cancel_fiscal_document_row.side_effect = annul_row
            picking.action_l10n_pt_cancel_documents()

        self.assertEqual(voided, ["remote-gt-pdf", "remote-gt-pdf-2"])
        first.invalidate_recordset()
        second.invalidate_recordset()
        self.assertEqual(first.state, "cancel")
        self.assertEqual(second.state, "cancel")
        self.assertTrue(picking.l10n_pt_doc_cancelled_date)

    def test_cancel_voids_an_unregistered_remote_document(self):
        """When the audit write failed after issuance, cancelling the
        delivery still voids the remote document the provider knows
        about — the missing row is not an orphan."""
        stub = Mock()

        def fake_create(document):
            document._l10n_pt_store_document("remote-gt-lost", "GT 2026A/13")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
        self.assertFalse(
            self.fiscal_documents.search(
                [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)]
            )
        )

        with self._provider_patch(run_cancel_template=True) as (_provider, stub):
            picking.action_l10n_pt_cancel_documents()
            stub._annul_unregistered_document.assert_called_once()
            (called_source,), _ = stub._annul_unregistered_document.call_args
            self.assertEqual(called_source, picking)
            stub._cancel_fiscal_document_row.assert_not_called()

    def test_cancel_without_any_provider_support_is_refused(self):
        """A provider that cannot annul documents — neither per row nor
        for a lost remote document — blocks the cancel instead of
        orphaning live remote documents."""
        stub = Mock()

        def fake_create(document):
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": "remote-gt-stuck",
                    "name": "GT 2026A/14",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document("remote-gt-stuck", "GT 2026A/14")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()

        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        with (
            patch.object(
                provider_model, "_provider_codes", return_value=[PROVIDER_CODE]
            ),
            self.assertRaisesRegex(UserError, "cancel"),
        ):
            picking.action_l10n_pt_cancel_documents()
        rows = self.fiscal_documents.search(
            [("source_model", "=", "stock.picking"), ("source_id", "=", picking.id)]
        )
        self.assertEqual(set(rows.mapped("state")), {"done"})

    def test_cancel_retry_skips_already_voided_rows(self):
        """A remote failure mid-cancel rolls the voiding back; the retry
        annuls each remote document again, but the provider answers
        "already canceled" for the first row and just mirrors it."""
        pdf = self._make_pdf()
        with self._issued_picking(pdf) as (picking, stub, first):
            second = self._issue_second_guide(picking, stub)

        remote_voids = []

        def fail_on_second(row):
            if row.doc_remote_id == "remote-gt-pdf-2":
                raise UserError(self.env._("provider down"))
            remote_voids.append(row.doc_remote_id)
            row._record_cancellation()

        remote_cancelled = {"remote-gt-pdf"}
        with self._provider_patch(run_cancel_template=True) as (_provider, stub):
            stub._cancel_fiscal_document_row.side_effect = fail_on_second
            with self.assertRaisesRegex(UserError, "down"):
                picking.action_l10n_pt_cancel_documents()
            first.invalidate_recordset()
            second.invalidate_recordset()
            self.assertEqual(first.state, "done")
            self.assertEqual(second.state, "done")

            def annul_idempotent(row):
                if row.doc_remote_id not in remote_cancelled:
                    remote_voids.append(row.doc_remote_id)
                row._record_cancellation()

            stub._cancel_fiscal_document_row.side_effect = annul_idempotent
            picking.action_l10n_pt_cancel_documents()

        self.assertEqual(remote_voids, ["remote-gt-pdf", "remote-gt-pdf-2"])
        first.invalidate_recordset()
        second.invalidate_recordset()
        self.assertEqual(first.state, "cancel")
        self.assertEqual(second.state, "cancel")

    def test_issuance_marks_each_attempt_with_an_ordinal(self):
        """The provider knows which issuance attempt it is serving: the
        first guide rides with ordinal 1 and a deliberate second guide
        with ordinal 2, so a retried attempt can replay the same remote
        document instead of minting a duplicate."""
        ordinals = []
        stub = Mock()

        def fake_create(document):
            ordinals.append(document.env.context.get("l10n_pt_issuance_ordinal"))
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": f"remote-gt-{len(ordinals)}",
                    "name": f"GT 2026A/2{len(ordinals)}",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document(
                f"remote-gt-{len(ordinals)}",
                f"GT 2026A/2{len(ordinals)}",
                additional=len(ordinals) > 1,
            )

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()
            picking.action_l10n_pt_issue_document()

        self.assertEqual(ordinals, [1, 2])

    def test_annulled_guides_still_consume_an_ordinal(self):
        """An annulled guide keeps its place in the intent sequence:
        the replacement issuance rides with ordinal 2 — the annulled
        row still counts, so its remote document is never replayed."""
        ordinals = []
        stub = Mock()

        def fake_create(document):
            ordinal = document.env.context.get("l10n_pt_issuance_ordinal")
            ordinals.append(ordinal)
            self.env["l10n_pt.fiscal.document"].create_fiscal_doc(
                {
                    "provider": PROVIDER_CODE,
                    "provider_account": "-",
                    "doc_type": "GT",
                    "doc_remote_id": f"remote-gt-{ordinal}",
                    "name": f"GT 2026A/3{ordinal}",
                    "document_kind": "transport",
                },
                source=document,
            )
            document._l10n_pt_store_document(
                f"remote-gt-{ordinal}",
                f"GT 2026A/3{ordinal}",
                additional=ordinal > 1,
            )

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            picking.action_confirm()
            for move in picking.move_ids:
                move.move_line_ids.quantity = 1
            picking.button_validate()

        def annul_row(row):
            row._record_cancellation()

        with self._provider_patch(run_cancel_template=True) as (_provider, stub):
            stub._cancel_fiscal_document_row.side_effect = annul_row
            picking.action_l10n_pt_cancel_documents()

        with self._provider_patch(stub):
            stub._create_fiscal_document.side_effect = fake_create
            picking.action_l10n_pt_issue_document()

        self.assertEqual(ordinals, [1, 2])

    def test_issuance_runs_the_provider_pre_flight_check(self):
        """Issuing a document validates it through the provider's
        pre-flight hook even when the caller never asked for it — the
        check is part of the issuance entry point, not of each flow."""
        stub = Mock()

        def fake_create(document):
            document._l10n_pt_store_document("remote-gt-preflight", "GT 2026A/41")

        stub._create_fiscal_document.side_effect = fake_create
        with self._provider_patch(stub):
            self._configure_type()
            picking = self._picking()
            stub._check_document_before_issue.reset_mock()
            picking.l10n_pt_create_document()
            stub._check_document_before_issue.assert_called_once()
