# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json
from decimal import ROUND_HALF_UP, Decimal
from unittest.mock import Mock, patch

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import common

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

PDF_BYTES = b"%PDF-1.4 faturacerto fixture"


def _fc_response(payload=None, status_code=200, content=None):
    response = Mock()
    response.status_code = status_code
    if content is not None:
        response.content = content
    else:
        response.content = json.dumps(payload).encode() if payload is not None else b""
    response.json.return_value = payload
    return response


def _series_entry(doc_type, serie_id, **overrides):
    entry = {
        "id": serie_id,
        "codigo": f"{doc_type}2026A",
        "tipo_documento": doc_type,
        "ano": 2026,
        "ativa": True,
        "comunicada": True,
        "tipo_serie": "N",
        "encerrada": False,
    }
    return entry | overrides


class _FaturaCertoTransport:
    """Fake ``requests.request`` routing FaturaCerto endpoints.

    ``post_document`` may be a dict, a callable receiving the JSON
    payload, or None for the default echo that computes totals from the
    lines. ``get_document`` is a callable receiving the remote id.
    Every call is recorded in ``calls``.
    """

    def __init__(
        self,
        *,
        series=None,
        post_document=None,
        post_status=201,
        get_document=None,
        retificaveis=None,
        pdf=PDF_BYTES,
        pdf_status=200,
        post_client=None,
        post_artigo=None,
        post_email=None,
        post_recibo=None,
        post_anular=None,
        anular_status=200,
        next_artigo_id=900,
    ):
        self.series = (
            series
            if series is not None
            else [
                _series_entry("FT", 1),
                _series_entry("NC", 2),
                _series_entry("RG", 3),
            ]
        )
        self.post_document = post_document
        self.post_status = post_status
        self.get_document = get_document
        self.retificaveis = retificaveis
        self.pdf = pdf
        self.pdf_status = pdf_status
        self.post_client = post_client
        self.post_artigo = post_artigo
        self.post_email = post_email
        self.post_recibo = post_recibo
        self.post_anular = post_anular
        self.anular_status = anular_status
        self.next_artigo_id = next_artigo_id
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        path = url.split("/api/v1/", 1)[-1]
        params = kwargs.get("params") or {}
        payload = kwargs.get("json")
        if method == "GET" and path == "series":
            doc_type = params.get("tipo_documento")
            data = [s for s in self.series if s.get("tipo_documento") == doc_type]
            return _fc_response({"data": data})
        if method == "POST" and path == "clientes":
            data = (
                self.post_client(payload)
                if callable(self.post_client)
                else (self.post_client or {"data": {"id": 77}})
            )
            return _fc_response(data, status_code=201)
        if method == "POST" and path == "artigos/obter-ou-criar":
            artigo_id = self.next_artigo_id
            self.next_artigo_id += 1
            data = (
                self.post_artigo(payload)
                if callable(self.post_artigo)
                else (self.post_artigo or {"data": {"id": artigo_id}})
            )
            return _fc_response(data, status_code=201)
        if method == "POST" and path == "documentos":
            data = (
                self.post_document(payload)
                if callable(self.post_document)
                else self.post_document
            )
            if data is None:
                data = self._echo_document(payload)
            return _fc_response(data, status_code=self.post_status)
        if method == "GET" and path.endswith("/linhas-retificaveis"):
            data = self.retificaveis
            if callable(data):
                data = data(path)
            return _fc_response({"data": data if data is not None else {"linhas": []}})
        if method == "GET" and path.endswith("/pdf"):
            return _fc_response(status_code=self.pdf_status, content=self.pdf)
        if method == "POST" and path.endswith("/enviar-email"):
            data = (
                self.post_email(payload)
                if callable(self.post_email)
                else (
                    self.post_email or {"data": {"enviado": True, "estado": "enviado"}}
                )
            )
            return _fc_response(data)
        if method == "POST" and path.endswith("/anular"):
            data = (
                self.post_anular(payload)
                if callable(self.post_anular)
                else (self.post_anular or {"data": {"estado": "anulado"}})
            )
            return _fc_response(data, status_code=self.anular_status)
        if method == "GET" and path.startswith("documentos/"):
            remote_id = path[len("documentos/") :]
            data = (
                self.get_document(remote_id)
                if callable(self.get_document)
                else self.get_document
            )
            return _fc_response(data)
        if method == "POST" and path == "recibos":
            data = (
                self.post_recibo(payload)
                if callable(self.post_recibo)
                else (self.post_recibo or {"data": {"id": 88}})
            )
            return _fc_response(data, status_code=201)
        raise AssertionError(f"Unexpected FaturaCerto call: {method} {url}")

    def _echo_document(self, payload, doc_id=501, serie_prefix=None):
        """Build a Documento response mirroring the request totals."""
        net = 0
        iva = 0
        remote_lines = []
        for index, line in enumerate(payload["linhas"], start=1):
            qty = Decimal(str(line["quantidade"]))
            price = Decimal(line["preco_unitario_centimos"])
            discount = Decimal(str(line.get("desconto_percentagem") or 0))
            line_net = int(
                (qty * price * (100 - discount) / 100).quantize(
                    Decimal(1), rounding=ROUND_HALF_UP
                )
            )
            net += line_net
            rate = Decimal(str(line["taxa_iva"]))
            iva += int(
                (Decimal(line_net) * rate / 100).quantize(
                    Decimal(1), rounding=ROUND_HALF_UP
                )
            )
            remote_lines.append(
                {
                    "id": 900 + index,
                    "artigo_id": line.get("artigo_id"),
                    "descricao": line.get("descricao"),
                    "quantidade": line["quantidade"],
                    "taxa_iva": line["taxa_iva"],
                }
            )
        serie = next((s for s in self.series if s["id"] == payload["serie_id"]), {})
        doc_type = serie.get("tipo_documento", "FT")
        prefix = serie_prefix or serie.get("codigo", "A")
        return {
            "data": {
                "id": doc_id,
                "tipo_documento": doc_type,
                "numero_completo": f"{doc_type} {prefix}/1",
                "atcud": "TESTATCUD-1",
                "estado": "emitido",
                "estado_pagamento": (
                    "em_aberto" if doc_type == "FT" else "nao_aplicavel"
                ),
                "data_emissao": payload["data_emissao"],
                "total_liquido_centimos": net,
                "total_iva_centimos": iva,
                "total_centimos": net + iva,
                "moeda": "EUR",
                "linhas": remote_lines,
            }
        }

    def posts(self, path="documentos"):
        return [
            call
            for call in self.calls
            if call["method"] == "POST" and call["url"].endswith(f"/api/v1/{path}")
        ]

    def gets(self, fragment):
        return [
            call
            for call in self.calls
            if call["method"] == "GET" and fragment in call["url"]
        ]


@common.tagged("post_install", "-at_install")
class TestFaturaCertoProvider(AccountTestInvoicingCommon):
    """The FaturaCerto adapter issues FT/NC documents through the API."""

    country_code = "PT"
    chart_template = "pt"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.change_company_country(cls.company, cls.env.ref("base.pt"))
        cls.company.l10n_pt_faturacerto_api_key = "TEST-API-KEY"
        cls.faturacerto_record = cls.env[
            "l10n_pt.invoice.provider.record"
        ]._register_provider("faturacerto")
        cls.sale_journal = cls.company_data["default_journal_sale"]
        cls.sale_journal.write({"l10n_pt_doc_provider_id": cls.faturacerto_record.id})
        cls.tax_23 = cls.company_data["default_tax_sale"]
        cls.consumer = cls.env["res.partner"].create({"name": "Final Consumer"})

    def _make_invoice(
        self,
        move_type="out_invoice",
        partner=None,
        lines=None,
        journal=None,
        **line_vals,
    ):
        if lines is None:
            line_vals = {
                "product_id": self.product_a.id,
                "name": "Widget",
                "quantity": 2,
                "price_unit": 100.0,
                "discount": 10.0,
                "tax_ids": [Command.set([self.tax_23.id])],
            } | line_vals
            lines = [Command.create(line_vals)]
        return self.env["account.move"].create(
            {
                "move_type": move_type,
                "partner_id": (partner or self.consumer).id,
                "journal_id": (journal or self.sale_journal).id,
                "invoice_date": "2026-01-15",
                "invoice_line_ids": lines,
            }
        )

    def _post_invoice(self, invoice, transport=None):
        transport = transport or _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        invoice.invalidate_recordset()
        return transport

    def test_post_issues_ft_and_caches_pdf(self):
        """Posting resolves the series, upserts article/client data, issues
        the FT and caches its PDF."""
        invoice = self._make_invoice()
        transport = self._post_invoice(invoice)
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_pt_doc_id, "501")
        self.assertEqual(invoice.l10n_pt_doc_number, "FT FT2026A/1")
        self.assertEqual(invoice.l10n_pt_faturacerto_environment, "sandbox")
        # Series lookup, article get-or-create, then the issuing POST,
        # then the official PDF.
        paths = [call["url"].split("/api/v1/", 1)[-1] for call in transport.calls]
        self.assertEqual(
            paths,
            [
                "series",
                "artigos/obter-ou-criar",
                "documentos",
                "documentos/501/pdf",
            ],
        )
        series_call = transport.calls[0]
        self.assertEqual(series_call["params"]["tipo_documento"], "FT")
        self.assertEqual(series_call["headers"]["Authorization"], "Bearer TEST-API-KEY")
        self.assertFalse(series_call["allow_redirects"])
        self.assertEqual(series_call["timeout"], (5, 30))
        article_call = transport.calls[1]
        self.assertEqual(
            article_call["json"]["referencia"],
            self.product_a.default_code or f"ODOO-P{self.product_a.id}",
        )
        self.assertEqual(article_call["json"]["tipo"], "mercadoria")
        post_call = transport.calls[2]
        payload = post_call["json"]
        self.assertEqual(payload["serie_id"], 1)
        self.assertEqual(payload["data_emissao"], "2026-01-15")
        self.assertNotIn("cliente_id", payload)
        self.assertTrue(payload["referencia_externa"].startswith("ODOO-"))
        self.assertLessEqual(len(payload["referencia_externa"]), 100)
        line = payload["linhas"][0]
        self.assertEqual(line["artigo_id"], 900)
        self.assertEqual(line["quantidade"], "2.000")
        self.assertEqual(line["preco_unitario_centimos"], 10000)
        self.assertEqual(line["desconto_percentagem"], 10.0)
        self.assertEqual(line["taxa_iva"], "23.00")
        # Remote line ids are stored for later credit-note matching.
        self.assertEqual(invoice.invoice_line_ids.l10n_pt_faturacerto_linha_id, 901)
        # The framework cached the provider PDF as the invoice document.
        self.assertTrue(invoice.invoice_pdf_report_id)
        self.assertEqual(bytes(invoice.invoice_pdf_report_id.raw), PDF_BYTES)

    def test_idempotent_replay_is_accepted(self):
        """A 200 replay of the same referencia_externa still links the doc."""
        invoice = self._make_invoice()
        transport = _FaturaCertoTransport(post_status=200)
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_pt_doc_id, "501")

    def test_unconfigured_journal_posts_without_issuing(self):
        """Without an API key the invoice posts but never reaches
        FaturaCerto."""
        self.company.l10n_pt_faturacerto_api_key = False
        invoice = self._make_invoice()
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        self.assertFalse(transport.calls)
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertFalse(invoice.l10n_pt_doc_id)

    def test_customer_receipts_pass_through(self):
        """out_receipt is not a fiscal invoice and bypasses FaturaCerto."""
        receipt = self._make_invoice(move_type="out_receipt")
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            receipt.action_post()
        receipt.invalidate_recordset()
        self.assertEqual(receipt.state, "posted")
        self.assertFalse(receipt.l10n_pt_doc_id)
        self.assertFalse(transport.calls)

    def _reverse_invoice(self, invoice, reason=None):
        wizard = self.env["account.move.reversal"].create(
            {
                "move_ids": [Command.set(invoice.ids)],
                "journal_id": invoice.journal_id.id,
                "company_id": invoice.company_id.id,
                **({"reason": reason} if reason else {}),
            }
        )
        wizard.refund_moves()
        return wizard.new_move_ids

    def test_credit_note_requires_reason(self):
        """A credit note without a FaturaCerto reason cannot be posted."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        credit = self._reverse_invoice(invoice)
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            credit.action_post()
        self.assertFalse(transport.posts())

    def test_credit_note_references_original_lines(self):
        """Posting a credit note emits an NC bound to the original doc."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        original_linha = invoice.invoice_line_ids.l10n_pt_faturacerto_linha_id
        credit = self._reverse_invoice(invoice, reason="Returned goods")
        self.assertEqual(credit.l10n_pt_faturacerto_credit_reason, "Returned goods")
        retificaveis = {
            "documento": {"id": 501, "numero_completo": "FT FT2026A/1"},
            "linhas": [
                {
                    "id": original_linha,
                    "artigo_id": 900,
                    "quantidade": "2.000",
                    "quantidade_por_creditar": "2.000",
                    "taxa_iva": 23.0,
                }
            ],
        }

        def issue_nc(payload):
            echo = _FaturaCertoTransport()
            return echo._echo_document(payload, doc_id=502)

        transport = _FaturaCertoTransport(
            post_document=issue_nc, retificaveis=retificaveis
        )
        with patch("requests.request", side_effect=transport):
            credit.action_post()
        credit.invalidate_recordset()
        self.assertEqual(credit.state, "posted")
        self.assertEqual(credit.l10n_pt_doc_id, "502")
        self.assertTrue(credit.l10n_pt_doc_number.startswith("NC "))
        post_call = transport.posts()[-1]
        payload = post_call["json"]
        self.assertEqual(payload["serie_id"], 2)
        self.assertEqual(payload["documento_referenciado_id"], 501)
        self.assertEqual(payload["motivo"], "Returned goods")
        self.assertEqual(
            payload["data_emissao"],
            fields.Date.to_string(credit.invoice_date),
        )
        line = payload["linhas"][0]
        self.assertEqual(line["linha_referenciada_id"], original_linha)
        self.assertEqual(line["quantidade"], "2.000")
        self.assertEqual(line["taxa_iva"], "23.00")

    def test_identified_partner_is_upserted(self):
        """A partner with a PT tax ID is synced as a FaturaCerto client."""
        partner = self.env["res.partner"].create(
            {
                "name": "Acme Lda",
                "vat": "PT 552 091 561",
                "country_id": self.env.ref("base.pt").id,
            }
        )
        invoice = self._make_invoice(partner=partner)
        transport = self._post_invoice(invoice)
        client_call = next(
            call for call in transport.calls if call["url"].endswith("/api/v1/clientes")
        )
        self.assertEqual(client_call["json"]["nif"], "552091561")
        self.assertEqual(client_call["json"]["pais"], "PT")
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["cliente_id"], 77)

    def _zero_sale_tax(self):
        return self.env["account.tax"].search(
            [
                ("company_id", "=", self.company.id),
                ("type_tax_use", "=", "sale"),
                ("amount_type", "=", "percent"),
                ("amount", "=", 0.0),
            ],
            limit=1,
        )

    def test_zero_tax_requires_exemption_code(self):
        """A 0% line without an exemption code blocks the posting."""
        exempt_tax = self._zero_sale_tax()
        self.assertTrue(exempt_tax)
        invoice = self._make_invoice(tax_ids=[Command.set([exempt_tax.id])])
        transport = _FaturaCertoTransport()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            invoice.action_post()
        self.assertFalse(transport.posts("documentos"))

    def test_zero_tax_sends_exemption_code(self):
        """A configured exemption code reaches the issued line."""
        exempt_tax = self._zero_sale_tax()
        self.assertTrue(exempt_tax)
        exempt_tax.l10n_pt_faturacerto_exemption_code = "M07"
        invoice = self._make_invoice(tax_ids=[Command.set([exempt_tax.id])])
        transport = self._post_invoice(invoice)
        payload = transport.posts("documentos")[-1]["json"]
        line = payload["linhas"][0]
        self.assertEqual(line["taxa_iva"], "0.00")
        self.assertEqual(line["motivo_isencao"], "M07")

    def test_journal_pinned_series_is_used(self):
        """A series code pinned on the journal selects that series."""
        self.sale_journal.l10n_pt_faturacerto_serie_ft = "FT2026B"
        transport = _FaturaCertoTransport(
            series=[
                _series_entry("FT", 11, codigo="FT2026A"),
                _series_entry("FT", 12, codigo="FT2026B", ano=2026),
                _series_entry("NC", 2),
                _series_entry("RG", 3),
            ]
        )
        invoice = self._make_invoice()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["serie_id"], 12)

    def test_document_series_overrides_journal_default(self):
        """A series chosen on the invoice beats the journal pin."""
        self.sale_journal.l10n_pt_faturacerto_serie_ft = "FT2026B"
        transport = _FaturaCertoTransport(
            series=[
                _series_entry("FT", 11, codigo="FT2026A"),
                _series_entry("FT", 12, codigo="FT2026B", ano=2026),
                _series_entry("NC", 2),
                _series_entry("RG", 3),
            ]
        )
        invoice = self._make_invoice()
        invoice.l10n_pt_faturacerto_serie = "FT2026A"
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        payload = transport.posts("documentos")[-1]["json"]
        self.assertEqual(payload["serie_id"], 11)

    def test_remote_mismatch_rejects_posting(self):
        """A remote document with wrong totals blocks the posting."""

        def bad_document(payload):
            data = _FaturaCertoTransport()._echo_document(payload)
            data["data"]["total_centimos"] += 1
            return data

        transport = _FaturaCertoTransport(post_document=bad_document)
        invoice = self._make_invoice()
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertFalse(invoice.l10n_pt_doc_id)

    def test_pdf_failure_keeps_issued_document(self):
        """A PDF outage does not undo an issued document."""
        transport = _FaturaCertoTransport(pdf_status=404, pdf=b"")
        invoice = self._make_invoice()
        with patch("requests.request", side_effect=transport):
            invoice.action_post()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(invoice.l10n_pt_doc_id, "501")
        self.assertFalse(invoice.invoice_pdf_report_id)

    def test_email_document_through_provider(self):
        """The send action calls the FaturaCerto email endpoint."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.action_l10n_pt_send_email()
        calls = [
            call
            for call in transport.calls
            if call["url"].endswith("/api/v1/documentos/501/enviar-email")
        ]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["method"], "POST")

    def test_receipt_issued_when_invoice_is_paid(self):
        """Paying the invoice issues an RG receipt on the RG series."""
        self.sale_journal.l10n_pt_faturacerto_issue_receipts = True
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport(
            get_document=lambda remote_id: {
                "data": {"id": 501, "estado_pagamento": "em_aberto"}
            }
        )
        with patch("requests.request", side_effect=transport):
            self.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=invoice.ids
            ).create({}).action_create_payments()
        # settle_document runs via _compute_payment_state (after_commit
        # calls directly while tests cannot commit)
        self.env.cr.flush()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "paid")
        receipt_calls = transport.posts("recibos")
        self.assertEqual(len(receipt_calls), 1)
        payload = receipt_calls[0]["json"]
        self.assertEqual(payload["serie_id"], 3)
        self.assertEqual(payload["documento_id"], 501)
        self.assertEqual(payload["metodo"], "transferencia")
        self.assertTrue(payload["referencia_externa"].startswith("ODOO-RG-"))

    def test_receipt_ignores_invoice_series_choice(self):
        """Settlement receipts resolve the RG series; the series picked
        for the invoice never leaks into them."""
        self.sale_journal.l10n_pt_faturacerto_issue_receipts = True
        invoice = self._make_invoice()
        invoice.l10n_pt_faturacerto_serie = "FT2026A"
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport(
            get_document=lambda remote_id: {
                "data": {"id": 501, "estado_pagamento": "em_aberto"}
            }
        )
        with patch("requests.request", side_effect=transport):
            self.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=invoice.ids
            ).create({}).action_create_payments()
            self.env.cr.flush()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "paid")
        receipt_calls = transport.posts("recibos")
        self.assertEqual(len(receipt_calls), 1)
        self.assertEqual(receipt_calls[0]["json"]["serie_id"], 3)

    def test_receipt_skipped_when_already_settled(self):
        """No receipt is issued when FaturaCerto already shows it paid."""
        self.sale_journal.l10n_pt_faturacerto_issue_receipts = True
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport(
            get_document=lambda remote_id: {
                "data": {"id": 501, "estado_pagamento": "pago"}
            }
        )
        with patch("requests.request", side_effect=transport):
            self.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=invoice.ids
            ).create({}).action_create_payments()
        # settle_document runs via _compute_payment_state (after_commit
        # calls directly while tests cannot commit)
        self.env.cr.flush()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.payment_state, "paid")
        self.assertFalse(transport.posts("recibos"))

    def test_cancel_voids_faturacerto_document(self):
        """Cancelling the invoice annuls the FaturaCerto document first."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport()
        with patch("requests.request", side_effect=transport):
            invoice.button_cancel()
        anular_calls = [
            call
            for call in transport.calls
            if call["url"].endswith("/api/v1/documentos/501/anular")
        ]
        self.assertEqual(len(anular_calls), 1)
        self.assertEqual(anular_calls[0]["method"], "POST")
        self.assertTrue(anular_calls[0]["json"]["motivo"])
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "cancel")

    def test_cancel_skipped_when_document_already_anulado(self):
        """An already-annulled remote document does not block the cancel."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport(
            get_document=lambda remote_id: {"data": {"id": 501, "estado": "anulado"}}
        )
        with patch("requests.request", side_effect=transport):
            invoice.button_cancel()
        self.assertFalse(
            [call for call in transport.calls if call["url"].endswith("/anular")]
        )
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "cancel")

    def test_cancel_blocked_when_faturacerto_refuses(self):
        """A refused annulment keeps the invoice posted."""
        invoice = self._make_invoice()
        self._post_invoice(invoice)
        transport = _FaturaCertoTransport(
            anular_status=422,
            post_anular={
                "message": "documento ja pago ou retificado nao se anula",
                "errors": {"documento": ["nao pode ser anulado"]},
            },
        )
        with (
            patch("requests.request", side_effect=transport),
            self.assertRaises(UserError),
        ):
            invoice.button_cancel()
        invoice.invalidate_recordset()
        self.assertEqual(invoice.state, "posted")
