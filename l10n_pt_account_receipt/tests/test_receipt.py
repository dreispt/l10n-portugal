# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import common

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.l10n_pt_account_receipt.models.account_move import (
    AccountMove,
)

PDF_BYTES = b"%PDF-1.4 receipt fixture"

# Invoice ids the fake provider "issued" — stands in for the
# provider-specific issuance markers (e.g. ``l10n_pt_doc_id``) a real
# adapter checks in ``supports_receipt``.
_ISSUED_INVOICES = set()


class _FakeReceiptProvider:
    """In-memory receipt provider discovered through the resolution seam.

    Mirrors a real adapter: ``supports_receipt`` only accepts invoices
    the provider issued (tracked in ``_ISSUED_INVOICES`` — a real
    adapter checks its own issuance markers), and receipts are stored
    as ``l10n_pt.invoice.receipt`` rows.
    """

    _provider_code = "fake"

    def __init__(self, env):
        self.env = env
        self.created = []
        self.cancelled = []

    def supports_receipt(self, document):
        return document.id in _ISSUED_INVOICES

    def create_receipt(self, document):
        Receipt = self.env["l10n_pt.invoice.receipt"].sudo()
        existing = Receipt.search(
            Receipt._l10n_pt_active_domain() + [("invoice_id", "=", document.id)],
            limit=1,
        )
        if existing:
            return existing
        self.created.append(document.id)
        return Receipt.create(
            {
                "invoice_id": document.id,
                "company_id": document.company_id.id,
                "state": "done",
                "payment_date": fields.Date.context_today(document),
                "currency_id": document.currency_id.id,
                "amount_total": document.amount_total,
            }
        )

    def cancel_receipt(self, document):
        self.cancelled.append(document.id)
        receipt = (
            self.env["l10n_pt.invoice.receipt"]
            .sudo()
            .search(
                self.env["l10n_pt.invoice.receipt"]._l10n_pt_active_domain()
                + [("invoice_id", "=", document.id)],
                limit=1,
            )
        )
        receipt.state = "cancel"
        return receipt

    def get_receipt_pdf(self, document):
        return PDF_BYTES


@common.tagged("post_install", "-at_install")
class TestPaymentReceipt(AccountTestInvoicingCommon):
    """Receipts are issued lazily for paid invoices and voided eagerly."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.sale_journal = cls.company_data["default_journal_sale"]
        cls.tax = cls.company_data["default_tax_sale"]
        cls.consumer = cls.env["res.partner"].create({"name": "Customer"})
        # Receipts are only applicable on PT sales journals; make the
        # test company Portuguese and opt the journal in explicitly.
        cls.company.account_fiscal_country_id = cls.env.ref("base.pt")
        # account.tax.country_id is driven by its tax group: move the
        # test tax into a PT group so invoice lines pass the fiscal
        # country constraint.
        pt_group = cls.env["account.tax.group"].create(
            {"name": "PT Taxes", "company_id": cls.company.id}
        )
        # The tax's stored country_id was computed before the fiscal
        # country was set to PT; align it or the group constraint fails.
        cls.tax.write({"country_id": cls.env.ref("base.pt"), "tax_group_id": pt_group})
        cls.sale_journal.l10n_pt_receipt_enabled = True

    def setUp(self):
        super().setUp()
        _ISSUED_INVOICES.clear()

    def _make_invoice(self, move_type="out_invoice", **line_vals):
        line_vals = {
            "product_id": self.product_a.id,
            "name": "Widget",
            "quantity": 1,
            "price_unit": 100.0,
            "tax_ids": [Command.set([self.tax.id])],
        } | line_vals
        invoice = self.env["account.move"].create(
            {
                "move_type": move_type,
                "partner_id": self.consumer.id,
                "journal_id": self.sale_journal.id,
                "invoice_date": "2026-01-15",
                "invoice_line_ids": [Command.create(line_vals)],
            }
        )
        invoice.action_post()
        return invoice

    def _issue_invoice(self, invoice):
        """Mark the invoice as issued through the fake provider."""
        _ISSUED_INVOICES.add(invoice.id)
        return invoice

    def _pay_invoice(self, invoice, amount=None):
        journal = self.company_data["default_journal_bank"]
        last_payment = self.env["account.payment"].search([], order="id desc", limit=1)
        vals = {"journal_id": journal.id}
        if amount is not None:
            vals["amount"] = amount
        wizard = (
            self.env["account.payment.register"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create(vals)
        )
        wizard.action_create_payments()
        return self.env["account.payment"].search([("id", ">", last_payment.id or 0)])

    def _use_provider(self):
        """Patch provider resolution to a fake; returns (patcher, fake)."""
        fake = _FakeReceiptProvider(self.env)

        def _resolve(recordself):
            recordself.ensure_one()
            return fake if fake.supports_receipt(recordself) else None

        patcher = patch.object(AccountMove, "_l10n_pt_receipt_provider", _resolve)
        return patcher, fake

    def _receipts(self, invoice):
        return self.env["l10n_pt.invoice.receipt"].search(
            [("invoice_id", "=", invoice.id)]
        )

    def test_paid_invoice_is_eligible(self):
        """A fully paid, provider-issued invoice is receipt-eligible."""
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        self._pay_invoice(invoice)
        invoice.invalidate_recordset()
        patcher, _fake = self._use_provider()
        with patcher:
            self.assertTrue(invoice.l10n_pt_receipt_eligible)
            self.assertFalse(invoice.l10n_pt_receipt_id)

    def test_unpaid_invoice_is_not_eligible(self):
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        patcher, _fake = self._use_provider()
        with patcher:
            self.assertFalse(invoice.l10n_pt_receipt_eligible)

    def test_receipts_applicable_only_on_pt_sales_journals(self):
        """The flag defaults on but only takes effect on PT sales
        journals — other journals and companies are never applicable."""
        Journal = self.env["account.journal"]
        # Non-PT company: even a sale journal is not applicable.
        non_pt = self.env["res.country"].search([("code", "!=", "PT")], limit=1)
        self.company.account_fiscal_country_id = non_pt
        sale = Journal.create({"name": "Sale", "code": "S1", "type": "sale"})
        bank = Journal.create({"name": "Bank", "code": "B1", "type": "bank"})
        self.assertTrue(sale.l10n_pt_receipt_enabled)
        self.assertFalse(sale._l10n_pt_receipt_applicable())
        self.assertFalse(bank._l10n_pt_receipt_applicable())
        self.company.account_fiscal_country_id = self.env.ref("base.pt")
        self.assertTrue(sale._l10n_pt_receipt_applicable())
        self.assertFalse(bank._l10n_pt_receipt_applicable())

    def test_receipt_state_transitions(self):
        """not_settled → can_be_settled → settled as the invoice is
        paid and the receipt issued; voiding returns it to
        can_be_settled. Inapplicable invoices stay not_applicable."""
        invoice = self._make_invoice()
        credit_note = self._make_invoice(move_type="out_refund")
        self._issue_invoice(invoice)
        invoice.invalidate_recordset()
        credit_note.invalidate_recordset()
        patcher, _fake = self._use_provider()
        with patcher:
            self.assertEqual(invoice.l10n_pt_receipt_state, "not_settled")
            self.assertEqual(credit_note.l10n_pt_receipt_state, "not_applicable")
            self._pay_invoice(invoice)
            invoice.invalidate_recordset()
            self.assertEqual(invoice.l10n_pt_receipt_state, "can_be_settled")
            invoice.action_l10n_pt_issue_receipts()
            invoice.invalidate_recordset()
            self.assertEqual(invoice.l10n_pt_receipt_state, "settled")
            invoice.action_l10n_pt_void_receipt()
            invoice.invalidate_recordset()
            self.assertEqual(invoice.l10n_pt_receipt_state, "can_be_settled")

    def test_disabled_journal_is_not_eligible(self):
        """Receipts can be switched off per sales journal."""
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        self._pay_invoice(invoice)
        invoice.invalidate_recordset()
        self.sale_journal.l10n_pt_receipt_enabled = False
        patcher, fake = self._use_provider()
        with patcher:
            self.assertFalse(invoice.l10n_pt_receipt_eligible)
            invoice.action_l10n_pt_issue_receipts()
        self.assertFalse(fake.created)

    def test_unissued_invoice_is_not_eligible(self):
        """An invoice never issued remotely cannot get a receipt."""
        invoice = self._make_invoice()
        self._pay_invoice(invoice)
        invoice.invalidate_recordset()
        patcher, _fake = self._use_provider()
        with patcher:
            self.assertFalse(invoice.l10n_pt_receipt_eligible)

    def test_partially_paid_invoice_is_not_eligible(self):
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        self._pay_invoice(invoice, amount=40)
        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "partial")
        patcher, _fake = self._use_provider()
        with patcher:
            self.assertFalse(invoice.l10n_pt_receipt_eligible)

    def test_invoice_settled_by_credit_note_only_is_not_eligible(self):
        """Settled entirely by credit notes (``reversed``): no receipt."""
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        credit_note = self._make_invoice(move_type="out_refund")
        invoice.js_assign_outstanding_line(
            credit_note.line_ids.filtered(
                lambda line: line.account_id.account_type == "asset_receivable"
            ).id
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "reversed")
        patcher, fake = self._use_provider()
        with patcher:
            self.assertFalse(invoice.l10n_pt_receipt_eligible)
            invoice.action_l10n_pt_issue_receipts()
        self.assertFalse(fake.created)

    def test_batch_issue_creates_receipts_for_eligible_invoices(self):
        """The mass action issues receipts only where eligible."""
        paid = self._make_invoice()
        self._issue_invoice(paid)
        self._pay_invoice(paid)
        unpaid = self._make_invoice()
        self._issue_invoice(unpaid)
        paid.invalidate_recordset()
        unpaid.invalidate_recordset()
        patcher, fake = self._use_provider()
        with patcher:
            paid.action_l10n_pt_issue_receipts()
        self.assertEqual(fake.created, [paid.id])
        receipts = self._receipts(paid)
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts.state, "done")
        self.assertEqual(receipts.invoice_id, paid)
        self.assertFalse(self._receipts(unpaid))

    def test_print_receipt_serves_the_pdf_attachment(self):
        """Print receipt returns the PDF attachment on the receipt."""
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        self._pay_invoice(invoice)
        invoice.invalidate_recordset()
        patcher, fake = self._use_provider()
        with patcher:
            invoice.action_l10n_pt_issue_receipts()
            self.assertEqual(fake.created, [invoice.id])
            receipt = self._receipts(invoice)
            receipt.pdf_attachment_id = self.env["ir.attachment"].create(
                {
                    "name": "receipt.pdf",
                    "raw": PDF_BYTES,
                    "mimetype": "application/pdf",
                    "res_model": "l10n_pt.invoice.receipt",
                    "res_id": receipt.id,
                }
            )
            action = invoice.action_l10n_pt_print_receipt()
        self.assertEqual(action["type"], "ir.actions.act_url")
        self.assertIn("/web/content/", action["url"])

    def test_unreconcile_is_blocked_until_the_receipt_is_voided(self):
        """An issued receipt blocks unreconciling; voiding it first
        frees the settlement."""
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        self._pay_invoice(invoice)
        invoice.invalidate_recordset()
        patcher, fake = self._use_provider()
        with patcher:
            invoice.action_l10n_pt_issue_receipts()
            receivable = invoice.line_ids.filtered(
                lambda line: line.account_id.account_type == "asset_receivable"
            )
            with self.assertRaises(UserError):
                receivable.remove_move_reconcile()
            # Nothing was unreconciled and the receipt stays active.
            self.assertEqual(invoice.payment_state, "paid")
            self.assertEqual(self._receipts(invoice).state, "done")
            invoice.action_l10n_pt_void_receipt()
            self.assertEqual(fake.cancelled, [invoice.id])
            receivable.remove_move_reconcile()
        self.assertEqual(self._receipts(invoice).state, "cancel")

    def test_void_receipt_without_active_receipt_fails(self):
        """The void action refuses when no receipt is active."""
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        self._pay_invoice(invoice)
        invoice.invalidate_recordset()
        patcher, fake = self._use_provider()
        with patcher, self.assertRaises(UserError):
            invoice.action_l10n_pt_void_receipt()
        self.assertFalse(fake.cancelled)

    def test_cancelled_invoice_voids_the_receipt(self):
        invoice = self._make_invoice()
        self._issue_invoice(invoice)
        self._pay_invoice(invoice)
        invoice.invalidate_recordset()
        patcher, fake = self._use_provider()
        with patcher:
            invoice.action_l10n_pt_issue_receipts()
            invoice.button_cancel()
        self.assertEqual(fake.cancelled, [invoice.id])
