# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from unittest.mock import patch

from psycopg2.errors import NotNullViolation, UniqueViolation

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import common, new_test_user, tagged
from odoo.tools import BinaryBytes, mute_logger


@tagged("post_install", "-at_install")
class TestFiscalDocument(common.TransactionCase):
    """The registry is the only write path for fiscal documents."""

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.registry = self.env["l10n_pt.fiscal.document"].sudo()

    def _vals(self, external_account="-", **overrides):
        return {
            "provider": "fake",
            "provider_account": external_account,
            "company_id": self.company.id,
            "doc_type": "FT",
            "document_kind": "invoice",
            "doc_remote_id": "42",
            "currency_id": self.company.currency_id.id,
        } | overrides

    def test_register_document_creates_row(self):
        document = self.registry.create_fiscal_doc(self._vals(), backfill=True)
        self.assertTrue(document.id)
        self.assertEqual(document.doc_remote_id, "42")
        self.assertEqual(document.document_kind, "invoice")

    def test_register_document_is_idempotent(self):
        """A provider replay returns the stored row unchanged."""
        first = self.registry.create_fiscal_doc(self._vals(), backfill=True)
        second = self.registry.create_fiscal_doc(
            self._vals(state="done", name="FT 1/1"), backfill=True
        )
        self.assertEqual(first, second)
        self.assertEqual(
            self.registry.search_count(
                [
                    ("provider", "=", "fake"),
                    ("doc_type", "=", "FT"),
                    ("doc_remote_id", "=", "42"),
                ]
            ),
            1,
        )

    @mute_logger("odoo.sql_db")
    def test_register_document_requires_keys(self):
        with self.assertRaises(NotNullViolation):
            self.registry.create_fiscal_doc(
                self._vals(doc_remote_id=False), backfill=True
            )

    def test_two_issuing_accounts_can_reuse_the_same_remote_id(self):
        """Each issuing account keeps an independent document history."""
        first_vals = self._vals(external_account="first")
        first = self.registry.create_fiscal_doc(first_vals, backfill=True)
        second = self.registry.create_fiscal_doc(
            self._vals(external_account="second"), backfill=True
        )
        self.assertNotEqual(first, second)
        self.assertEqual(first.provider_account, "first")
        self.assertEqual(second.provider_account, "second")
        self.assertEqual(first.provider, second.provider)
        self.assertEqual(
            self.registry.create_fiscal_doc(first_vals, backfill=True), first
        )

    @mute_logger("odoo.sql_db")
    def test_document_kind_is_required(self):
        with self.assertRaises(NotNullViolation):
            self.registry.create_fiscal_doc(
                self._vals(document_kind=False), backfill=True
            )

    def test_registered_document_opens_its_source(self):
        """An importer can link a fiscal document by passing its source record."""
        move = self._make_move()
        document = self.registry.create_fiscal_doc(
            self._vals(), source=move, backfill=True
        )
        self.assertEqual(document.action_open_related_document()["res_id"], move.id)

    def test_import_without_source_does_not_guess_source(self):
        if "l10n_pt_doc_id" not in self.env["account.move"]._fields:
            self.skipTest("No provider-linked account.move available")
        move = self._make_move()
        provider_model = self.env["l10n_pt.fiscal.provider"].__class__
        # Selection fields validate writes against ``_selection``;
        # registering a fake code needs it whitelisted for the test.
        with patch.dict(
            provider_model._fields["code"]._selection, {"fake": "Fake Provider"}
        ):
            provider = self.env["l10n_pt.fiscal.provider"].create(
                {"name": "Fake Provider", "code": "fake"}
            )
        move.sudo().write(
            {
                "l10n_pt_doc_provider_id": provider.id,
                "l10n_pt_doc_id": "remote-42",
            }
        )
        document = self.registry.create_fiscal_doc(
            self._vals(doc_remote_id="remote-42", company_id=move.company_id.id),
            backfill=True,
        )
        self.assertFalse(document.source_model)

    def _make_move(self):
        journal = self.env["account.journal"].create(
            {
                "name": "Registry test",
                "code": "RGST",
                "type": "general",
                "company_id": self.company.id,
            }
        )
        return self.env["account.move"].create({"journal_id": journal.id})

    def test_accounting_history_is_not_visible_to_other_internal_users(self):
        """Accounting readers can browse their fiscal history; other staff cannot."""
        move = self._make_move()
        linked = self.registry.create_fiscal_doc(self._vals(), source=move)
        historical = self.registry.create_fiscal_doc(
            self._vals(doc_remote_id="historical"), backfill=True
        )
        reader = new_test_user(
            self.env,
            login="fiscal_accounting_reader",
            groups="account.group_account_readonly",
        )
        employee = new_test_user(
            self.env, login="fiscal_internal_employee", groups="base.group_user"
        )
        domain = [("id", "in", (linked | historical).ids)]
        self.assertEqual(
            set(self.registry.with_user(reader).search(domain).ids),
            set((linked | historical).ids),
        )
        self.assertFalse(self.registry.with_user(employee).search(domain))
        for document in linked | historical:
            with self.assertRaises(AccessError):
                document.with_user(employee).read(["preview_url"])

    def test_family_cannot_move_away_from_an_archived_series(self):
        """Even archived numbering series stay with their original company."""
        other_company = self.env["res.company"].create({"name": "Other issuer"})
        family = self.env["l10n_pt.fiscal.series.family"].create(
            {"name": "Main", "company_id": self.company.id}
        )
        self.env["l10n_pt.fiscal.series"].create(
            {"name": "Main FT", "code": "MAIN", "family_id": family.id, "active": False}
        )
        with self.assertRaises(ValidationError):
            family.company_id = other_company
        self.assertEqual(family.company_id, self.company)

    def test_historical_preview_uses_its_provider_link_not_the_current_invoice_pdf(
        self,
    ):
        move = self._make_move()
        move.invoice_pdf_report_file = BinaryBytes(b"JVBERi0xLjQ=")
        self.assertTrue(move.invoice_pdf_report_id)
        url = "https://example.com/historical-document"
        document = self.registry.create_fiscal_doc(
            self._vals(preview_url=url), source=move, backfill=True
        )
        self.assertEqual(document.action_preview()["url"], url)

    def test_confirmed_cancellation_stops_serving_the_old_preview(self):
        """A confirmed cancellation does not serve the old provider preview."""
        url = "https://example.com/issued-document"
        document = self.registry.create_fiscal_doc(
            self._vals(state="done", preview_url=url), backfill=True
        )
        self.assertEqual(document.action_preview()["url"], url)
        document._record_cancellation()
        self.assertEqual(document.state, "cancel")
        with self.assertRaisesRegex(UserError, "No PDF is available"):
            document.action_preview()

    def test_unlinked_document_can_be_linked_on_replay(self):
        """The registry can record a document before its source is known."""
        vals = self._vals(name="FT 1/1")
        document = self.registry.create_fiscal_doc(vals)
        self.assertEqual(document.doc_remote_id, "42")
        self.assertFalse(document.source_model)
        self.assertEqual(self.registry.create_fiscal_doc(vals), document)
        self.assertFalse(document.source_model)

        move = self._make_move()
        self.assertEqual(self.registry.create_fiscal_doc(vals, source=move), document)
        self.assertEqual(self.registry.create_fiscal_doc(vals), document)
        self.assertEqual(document.action_open_related_document()["res_id"], move.id)

    @mute_logger("odoo.sql_db")
    def test_registry_database_failure_propagates(self):
        """Issuance reports a registry database failure to its caller."""
        move = self._make_move()
        result = self._vals(name="FT 1/1")
        registered = self.registry.create_fiscal_doc(result, source=move, backfill=True)

        # Simulate a concurrent registration that the initial lookup missed.
        with (
            patch.object(
                type(self.registry), "search", return_value=self.registry.browse()
            ),
            self.assertRaises(UniqueViolation),
        ):
            self.registry.create_fiscal_doc(result, source=move)
        self.assertEqual(self.registry.search([("id", "=", registered.id)]), registered)
