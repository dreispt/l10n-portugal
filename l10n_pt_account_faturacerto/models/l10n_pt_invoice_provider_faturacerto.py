# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# Reference: https://faturacerto.pt/documentacao/api (OpenAPI 3.1)

import hashlib
import json
import logging
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import requests

from odoo import api, exceptions, fields, models

_logger = logging.getLogger(__name__)

BASE_URLS = {
    "sandbox": "https://sandbox.faturacerto.pt/api/v1",
    "production": "https://faturacerto.pt/api/v1",
}
CONSUMER_FISCAL_ID = "999999990"
DOCUMENT_TYPES = {"out_invoice": "FT", "out_refund": "NC"}
SERIES_FIELDS = {
    "FT": "l10n_pt_faturacerto_serie_ft",
    "NC": "l10n_pt_faturacerto_serie_nc",
    "RG": "l10n_pt_faturacerto_serie_rg",
}
VALID_TAX_RATES = {
    "0.00",
    "4.00",
    "6.00",
    "9.00",
    "12.00",
    "13.00",
    "16.00",
    "22.00",
    "23.00",
}
SKIPPED_LINE_TYPES = ("line_section", "line_subsection", "line_note")
# POST endpoints where a 409 means "system time before last document":
# the API documents a single retry with confirmar_hora_sistema.
CONFIRM_409_PATHS = {"documentos", "recibos"}


class L10nPtInvoiceProviderFaturacerto(models.AbstractModel):
    _name = "l10n_pt.invoice.provider.faturacerto"
    _inherit = "l10n_pt.invoice.provider"
    _description = "FaturaCerto"

    _provider_code = "faturacerto"

    # -- l10n_pt.invoice.provider contract ---------------------------------

    @api.private
    def is_available(self, journal):
        company = journal.company_id.sudo()
        return bool(
            journal.type == "sale"
            and journal.country_code == "PT"
            and company.l10n_pt_faturacerto_api_key
        )

    @api.private
    def get_document_type(self, document):
        if document._name != "account.move":
            return False
        return DOCUMENT_TYPES.get(document.move_type, False)

    @api.private
    def create_document(self, document):
        document.ensure_one()
        document.check_access("write")
        if document.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not assigned to the FaturaCerto provider.",
                    doc=document.display_name,
                )
            )
        if document.state != "posted":
            raise exceptions.UserError(
                self.env._("Post the invoice before issuing the FaturaCerto document.")
            )
        if document.l10n_pt_doc_id:
            return
        self._check_document_before_issue(document)
        payload = self._prepare_document(document)
        # referencia_externa fingerprints the payload: an identical retry
        # replays the issued document (200), changed data gets a new
        # reference and can never silently adopt a previous document.
        fingerprint = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        seed = self.env["ir.config_parameter"].sudo().get_str("database.uuid")
        if not seed:
            raise exceptions.UserError(
                self.env._(
                    "Cannot issue the FaturaCerto document: the database has "
                    "no stable identifier for idempotent issuance."
                )
            )
        tx_id = hashlib.sha256(f"{seed}:{document.id}".encode()).hexdigest()[:16]
        payload["referencia_externa"] = f"ODOO-{tx_id}-{fingerprint}"
        company = document.company_id
        environment = self._document_environment(document)
        result = self._request(
            company,
            environment,
            "POST",
            "documentos",
            payload=payload,
            expected_status=(201, 200),
            empresa_in_body=True,
            confirm_retry=True,
        )
        remote_id, number = self._check_remote_result(document, result)
        document._l10n_pt_store_document(
            remote_id,
            number,
            extra={"l10n_pt_faturacerto_environment": environment},
        )
        self._store_line_ids(document, result)

    @api.private
    def settle_document(self, document):
        document.ensure_one()
        document.check_access("read")
        if (
            document.l10n_pt_doc_provider_id.code != "faturacerto"
            or not document.l10n_pt_doc_id
            or document.move_type != "out_invoice"
        ):
            return
        journal = document.journal_id
        if not journal.l10n_pt_faturacerto_issue_receipts:
            return
        environment = self._document_environment(document)
        company = document.company_id
        try:
            if not str(document.l10n_pt_doc_id).isdigit():
                raise exceptions.UserError(
                    self.env._("Invalid FaturaCerto document identifier.")
                )
            detail = self._request(
                company,
                environment,
                "GET",
                f"documentos/{document.l10n_pt_doc_id}",
            )
            estado = (detail.get("data") or {}).get("estado_pagamento")
            if estado not in ("em_aberto", "parcial"):
                return
            serie_id = self._resolve_series(document, "RG")
            seed = self.env["ir.config_parameter"].sudo().get_str("database.uuid")
            self._request(
                company,
                environment,
                "POST",
                "recibos",
                payload={
                    "serie_id": serie_id,
                    "documento_id": int(document.l10n_pt_doc_id),
                    "metodo": journal.l10n_pt_faturacerto_receipt_method,
                    "data_pagamento": fields.Date.to_string(
                        fields.Date.context_today(document)
                    ),
                    "referencia_externa": f"ODOO-RG-{seed[:8]}-{document.id}",
                },
                expected_status=(201, 200),
                empresa_in_body=True,
                confirm_retry=True,
            )
        except exceptions.UserError as error:
            # Settlement sync is best-effort: the invoice stays paid in
            # Odoo and can be reconciled manually in FaturaCerto.
            _logger.warning(
                "FaturaCerto receipt for %s failed: %s",
                document.display_name,
                error,
            )

    @api.private
    def cancel_document(self, document):
        document.ensure_one()
        document.check_access("write")
        if (
            document.l10n_pt_doc_provider_id.code != "faturacerto"
            or not document.l10n_pt_doc_id
        ):
            return
        remote_id = document.l10n_pt_doc_id
        if not str(remote_id).isdigit() or int(remote_id) <= 0:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto document identifier on %(doc)s is invalid.",
                    doc=document.display_name,
                )
            )
        environment = self._document_environment(document)
        # Idempotent: a document already annulled remotely counts as voided,
        # so a retried batch cancel does not fail on it.
        detail = self._request(
            document.company_id, environment, "GET", f"documentos/{remote_id}"
        )
        data = detail.get("data") if isinstance(detail, dict) else None
        if isinstance(data, dict) and data.get("estado") == "anulado":
            return
        # The API refuses to annul paid or already-rectified documents
        # (422); that error propagates and blocks the local cancel.
        self._request(
            document.company_id,
            environment,
            "POST",
            f"documentos/{remote_id}/anular",
            payload={"motivo": "Anulado no Odoo"},
            expected_status=200,
        )

    @api.private
    def get_document_pdf(self, document):
        document.ensure_one()
        document.check_access("read")
        if document.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not a FaturaCerto document.",
                    doc=document.display_name,
                )
            )
        remote_id = document.l10n_pt_doc_id
        if not str(remote_id or "").isdigit() or int(remote_id) <= 0:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto document identifier on %(doc)s is invalid.",
                    doc=document.display_name,
                )
            )
        environment = self._document_environment(document)
        content = self._request(
            document.company_id,
            environment,
            "GET",
            f"documentos/{remote_id}/pdf",
            pdf=True,
        )
        if not (isinstance(content, bytes) and content.startswith(b"%PDF-")):
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto document PDF is unavailable. Try again later."
                )
            )
        return content

    @api.private
    def can_email_document(self, journal):
        return self.is_available(journal)

    @api.private
    def email_document(self, document, ignore_no_config=False):
        document.ensure_one()
        document.check_access("write")
        if document.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not a FaturaCerto document.",
                    doc=document.display_name,
                )
            )
        if not document.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s has no issued FaturaCerto document.",
                    doc=document.display_name,
                )
            )
        environment = self._document_environment(document)
        result = self._request(
            document.company_id,
            environment,
            "POST",
            f"documentos/{document.l10n_pt_doc_id}/enviar-email",
            payload={},
            expected_status=200,
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict) or data.get("enviado") is not True:
            motivo = ""
            if isinstance(data, dict) and data.get("motivo"):
                motivo = f": {data['motivo']}"
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto did not send the document email%(motivo)s.",
                    motivo=motivo,
                )
            )

    # -- Validation ---------------------------------------------------------

    def _check_document_before_issue(self, document):
        """Reject unsupported documents and missing configuration.

        Called before posting (through ``account.move._post``) and again
        inside ``create_document`` so both paths enforce the same rules.
        """
        document.ensure_one()
        document_type = self.get_document_type(document)
        if document_type not in ("FT", "NC"):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto issues only FT customer invoices and NC "
                    "credit notes through this integration; other document "
                    "types are not supported."
                )
            )
        if document.currency_id.name != "EUR":
            raise exceptions.UserError(
                self.env._("FaturaCerto invoices must be issued in EUR.")
            )
        if document.invoice_cash_rounding_id:
            raise exceptions.UserError(
                self.env._("FaturaCerto invoices cannot use cash rounding.")
            )
        if "debit_origin_id" in document._fields and document.debit_origin_id:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto integration does not support debit "
                    "notes; invoice debit origins cannot be issued."
                )
            )
        journal = document.journal_id
        if journal.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The journal %(journal)s is not assigned to the "
                    "FaturaCerto provider.",
                    journal=journal.display_name,
                )
            )
        if not self.is_available(journal):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto is not configured for journal %(journal)s: "
                    "set the API key and environment on the company.",
                    journal=journal.display_name,
                )
            )
        environment = self._document_environment(document)
        if environment == "production" and self.env[
            "ir.config_parameter"
        ].sudo().get_bool("database.is_neutralized"):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto production mode is not allowed on a "
                    "neutralized database; use the sandbox or a real database."
                )
            )
        if document_type == "NC":
            self._check_credit_document(document)

    def _check_credit_document(self, document):
        reason = (document.l10n_pt_faturacerto_credit_reason or "").strip()
        if not reason:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto credit notes require a reason; set the "
                    "FaturaCerto Credit Reason on %(doc)s.",
                    doc=document.display_name,
                )
            )
        if len(reason) > 50:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto credit reason on %(doc)s is longer "
                    "than 50 characters; shorten it before posting.",
                    doc=document.display_name,
                )
            )
        original = document.reversed_entry_id
        if (
            not original
            or original.move_type != "out_invoice"
            or original.state != "posted"
        ):
            raise exceptions.UserError(
                self.env._(
                    "A FaturaCerto credit note must reverse a posted "
                    "customer invoice; %(doc)s has no valid original invoice.",
                    doc=document.display_name,
                )
            )
        if original.l10n_pt_doc_provider_id.code != "faturacerto":
            raise exceptions.UserError(
                self.env._(
                    "The original invoice %(invoice)s was not issued "
                    "through FaturaCerto.",
                    invoice=original.display_name,
                )
            )
        if not original.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The original invoice %(invoice)s has no issued "
                    "FaturaCerto document; post and issue it before crediting.",
                    invoice=original.display_name,
                )
            )
        if (
            original.company_id != document.company_id
            or original.commercial_partner_id != document.commercial_partner_id
        ):
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto credit note %(doc)s must belong to the "
                    "same company and customer as its original invoice.",
                    doc=document.display_name,
                )
            )

    # -- Payload ------------------------------------------------------------

    def _prepare_document(self, document):
        """Build the POST /documentos body (without referencia_externa)."""
        document.ensure_one()
        document_type = self.get_document_type(document)
        journal = document.journal_id
        vals = {
            "serie_id": self._resolve_series(document, document_type),
            "data_emissao": fields.Date.to_string(document.invoice_date),
        }
        if document.invoice_date_due:
            vals["data_vencimento"] = fields.Date.to_string(document.invoice_date_due)
        empresa_id = journal.company_id.sudo().l10n_pt_faturacerto_empresa_id
        if empresa_id:
            vals["empresa_id"] = empresa_id
        cliente_id = self._prepare_document_client(document)
        if cliente_id:
            vals["cliente_id"] = cliente_id
        if document_type == "NC":
            original = document.reversed_entry_id
            vals["documento_referenciado_id"] = int(original.l10n_pt_doc_id)
            vals["motivo"] = document.l10n_pt_faturacerto_credit_reason.strip()
            vals["linhas"] = self._prepare_credit_lines(document, original)
        else:
            articles = {}
            vals["linhas"] = [
                self._prepare_document_line(line, articles)
                for line in self._prepare_document_lines(document)
            ]
        return vals

    def _prepare_document_lines(self, document):
        lines = []
        for line in document.invoice_line_ids:
            if line.display_type == "product":
                lines.append(line)
            elif line.display_type not in SKIPPED_LINE_TYPES:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s has an unsupported type for "
                        "FaturaCerto; only products, sections and notes are "
                        "supported.",
                        line=line.display_name,
                    )
                )
        if not lines:
            raise exceptions.UserError(
                self.env._("The invoice has no products to issue in FaturaCerto.")
            )
        return lines

    def _prepare_document_line(self, line, articles):
        item = {
            "artigo_id": self._resolve_artigo(line, articles),
            "descricao": (line.name or "").strip()[:255],
            "quantidade": f"{line.quantity:.3f}",
            "preco_unitario_centimos": self._line_price_cents(line),
            "taxa_iva": self._line_tax_rate(line),
        }
        motivo = self._line_exemption_code(line)
        if motivo:
            item["motivo_isencao"] = motivo
        if line.discount:
            item["desconto_percentagem"] = line.discount
        return item

    def _prepare_credit_lines(self, document, original):
        """Build NC lines referencing the original document's lines."""
        document.ensure_one()
        retificaveis = self._get_retificaveis(document, original)
        remaining = {entry["id"]: entry for entry in retificaveis}
        items = []
        for line in self._prepare_document_lines(document):
            original_line = self._match_original_line(line, original)
            linha_id = original_line.l10n_pt_faturacerto_linha_id
            entry = remaining.get(linha_id)
            if entry is None:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s points to FaturaCerto line "
                        "%(remote)s which is not retificable on the "
                        "original document; reconcile it in FaturaCerto.",
                        line=line.display_name,
                        remote=linha_id,
                    )
                )
            try:
                creditable = Decimal(str(entry.get("quantidade_por_creditar")))
            except (InvalidOperation, TypeError, ValueError):
                creditable = Decimal("NaN")
            if not creditable.is_finite() or abs(line.quantity) > creditable:
                raise exceptions.UserError(
                    self.env._(
                        "Invoice line %(line)s credits more than the "
                        "original FaturaCerto quantity; reduce the "
                        "quantity before posting.",
                        line=line.display_name,
                    )
                )
            item = {
                "linha_referenciada_id": linha_id,
                "artigo_id": entry.get("artigo_id"),
                "descricao": (line.name or "").strip()[:255],
                "quantidade": f"{abs(line.quantity):.3f}",
                "preco_unitario_centimos": self._line_price_cents(line),
                "taxa_iva": self._line_tax_rate(line),
            }
            motivo = self._line_exemption_code(line)
            if motivo:
                item["motivo_isencao"] = motivo
            if line.discount:
                item["desconto_percentagem"] = line.discount
            items.append(item)
        return items

    def _match_original_line(self, line, original):
        """Find the original invoice line a credit line rectifies."""
        candidates = original.invoice_line_ids.filtered(
            lambda aml: (
                aml.display_type == "product" and aml.l10n_pt_faturacerto_linha_id
            )
        )
        if line.product_id:
            matches = candidates.filtered(lambda aml: aml.product_id == line.product_id)
        else:
            name = (line.name or "").strip()
            matches = candidates.filtered(
                lambda aml: not aml.product_id and (aml.name or "").strip() == name
            )
        if len(matches) != 1:
            raise exceptions.UserError(
                self.env._(
                    "Invoice line %(line)s does not match exactly one "
                    "product line of the original invoice %(invoice)s; "
                    "merge or adjust the credit lines before posting.",
                    line=line.display_name,
                    invoice=original.display_name,
                )
            )
        return matches

    def _get_retificaveis(self, document, original):
        result = self._request(
            document.company_id,
            self._document_environment(document),
            "GET",
            f"documentos/{original.l10n_pt_doc_id}/linhas-retificaveis",
        )
        data = result.get("data") if isinstance(result, dict) else None
        linhas = data.get("linhas") if isinstance(data, dict) else None
        if not isinstance(linhas, list) or not all(
            isinstance(entry, dict) and entry.get("id") for entry in linhas
        ):
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto returned an unexpected rectifiable-lines "
                    "response for %(invoice)s; reconcile it in FaturaCerto.",
                    invoice=original.display_name,
                )
            )
        return linhas

    def _resolve_artigo(self, line, articles):
        """Return the catalog article id, creating it via get-or-create."""
        product = line.product_id
        if product and product.default_code:
            referencia = product.default_code[:60]
        elif product:
            referencia = f"ODOO-P{product.id}"
        else:
            digest = hashlib.sha1((line.name or "").strip().encode()).hexdigest()[:12]
            referencia = f"ODOO-DESC-{digest}"
        if referencia in articles:
            return articles[referencia]
        tax = line.tax_ids[0] if line.tax_ids else None
        unidade = "UN"
        if product and product.uom_id:
            unidade = (product.uom_id.name or "UN")[:12]
        payload = {
            "referencia": referencia,
            "descricao": ((line.name or (product.name if product else "")) or "")[:255]
            or referencia,
            "tipo": (
                "mercadoria" if product and product.type != "service" else "servico"
            ),
            "unidade": unidade,
            "taxa_iva": float(tax.amount) if tax else 0.0,
            "preco_unitario_centimos": self._line_price_cents(line),
        }
        result = self._request(
            line.company_id or self.env.company,
            self._document_environment(line.move_id),
            "POST",
            "artigos/obter-ou-criar",
            payload=payload,
            expected_status=(200, 201),
            empresa_in_body=True,
        )
        artigo_id = (
            (result.get("data") or {}).get("id") if isinstance(result, dict) else None
        )
        if not artigo_id:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto did not return an article id for invoice "
                    "line %(line)s.",
                    line=line.display_name,
                )
            )
        articles[referencia] = artigo_id
        return artigo_id

    @staticmethod
    def _line_price_cents(line):
        """Net unit price in cents, removing included VAT when needed."""
        price = Decimal(str(line.price_unit))
        tax = line.tax_ids[0] if len(line.tax_ids) == 1 else None
        if tax and tax.price_include and tax.amount:
            price = price / (Decimal(1) + Decimal(str(tax.amount)) / Decimal(100))
        return int((price * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def _line_tax_rate(self, line):
        if len(line.tax_ids) != 1:
            raise exceptions.UserError(
                self.env._(
                    "Invoice line %(line)s must have exactly one tax for FaturaCerto.",
                    line=line.display_name,
                )
            )
        return self._tax_rate_code(line.tax_ids[0], line)

    def _line_exemption_code(self, line):
        if len(line.tax_ids) != 1:
            return None
        tax = line.tax_ids[0]
        if tax.amount != 0:
            return None
        code = tax.l10n_pt_faturacerto_exemption_code
        if not code:
            raise exceptions.UserError(
                self.env._(
                    "The zero-percent tax on invoice line %(line)s has no "
                    "FaturaCerto VAT exemption code; set it on the tax "
                    "before issuing.",
                    line=line.display_name,
                )
            )
        return code

    def _tax_rate_code(self, tax, line):
        if (
            tax.amount_type != "percent"
            or tax.type_tax_use != "sale"
            or tax.country_id.code != "PT"
        ):
            raise exceptions.UserError(
                self.env._(
                    "The tax on invoice line %(line)s is not a mainland "
                    "Portuguese sales tax supported by FaturaCerto.",
                    line=line.display_name,
                )
            )
        for document_type in ("invoice", "refund"):
            rows = tax.repartition_line_ids.filtered_domain(
                [
                    ("document_type", "=", document_type),
                    ("repartition_type", "=", "tax"),
                ]
            )
            if len(rows) != 1 or rows.factor_percent != 100:
                raise exceptions.UserError(
                    self.env._(
                        "The tax on invoice line %(line)s has a "
                        "non-standard repartition that FaturaCerto cannot "
                        "issue.",
                        line=line.display_name,
                    )
                )
        rate = f"{tax.amount:.2f}"
        if rate not in VALID_TAX_RATES:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto only supports the fiscal-space IVA rates "
                    "(0%%, 4%%, 6%%, 9%%, 12%%, 13%%, 16%%, 22%% or 23%%); "
                    "the tax on invoice line %(line)s uses %(rate)s%%.",
                    line=line.display_name,
                    rate=tax.amount,
                )
            )
        return rate

    def _prepare_document_client(self, document):
        """Upsert the partner as a FaturaCerto client; return its id.

        Only identified customers (with a tax ID) are synced — the API
        upserts by NIF, and NIF-less records would duplicate on every
        invoice. Partners without a usable tax ID issue as final consumer.
        """
        partner = document.partner_id
        commercial = document.commercial_partner_id or partner
        vat = re.sub(r"\s+", "", commercial.vat or "")
        if not vat or vat.upper() in (
            CONSUMER_FISCAL_ID,
            f"PT{CONSUMER_FISCAL_ID}",
        ):
            return None
        country = commercial.country_id or partner.country_id
        if not country:
            raise exceptions.UserError(
                self.env._(
                    "The invoice partner %(partner)s has a tax ID but no "
                    "country; set the country before issuing in FaturaCerto.",
                    partner=commercial.display_name,
                )
            )
        if country.code and vat[:2].upper() == country.code and len(vat) > 2:
            vat = vat[2:]
        if country.code == "PT" and not re.fullmatch(r"[0-9]{9}", vat):
            raise exceptions.UserError(
                self.env._(
                    "The Portuguese tax ID on %(partner)s is not a valid "
                    "9-digit number; fix it before issuing in FaturaCerto.",
                    partner=commercial.display_name,
                )
            )
        payload = {
            "nome": commercial.name,
            "nif": vat,
            "pais": country.code or "PT",
        }
        address = ", ".join(part for part in (partner.street, partner.street2) if part)
        for key, value in (
            ("morada", address),
            ("codigo_postal", partner.zip),
            ("localidade", partner.city),
            ("email", partner.email or commercial.email),
        ):
            if value:
                payload[key] = value
        environment = self._document_environment(document)
        result = self._request(
            document.company_id,
            environment,
            "POST",
            "clientes",
            payload=payload,
            expected_status=(200, 201),
            empresa_in_body=True,
        )
        cliente_id = (
            (result.get("data") or {}).get("id") if isinstance(result, dict) else None
        )
        if not cliente_id:
            raise exceptions.UserError(
                self.env._(
                    "FaturaCerto did not return a client id for %(partner)s.",
                    partner=commercial.display_name,
                )
            )
        return cliente_id

    # -- Series -------------------------------------------------------------

    def _series_candidates(self, document, doc_type):
        """Return the issuable series for a document type.

        Series are annual and AT-communicated out of band; the API advises
        resolving them at runtime instead of storing ids. Only active,
        AT-communicated, non-recovery series qualify.
        """
        document.ensure_one()
        result = self._request(
            document.company_id,
            self._document_environment(document),
            "GET",
            "series",
            params={"tipo_documento": doc_type, "ativa": "true"},
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list):
            raise exceptions.UserError(
                self.env._("FaturaCerto returned an unexpected series list.")
            )
        return [
            serie
            for serie in data
            if isinstance(serie, dict)
            and serie.get("comunicada") is True
            and serie.get("tipo_serie", "N") == "N"
            and serie.get("encerrada") is not True
            and serie.get("id")
        ]

    def _resolve_series(self, document, doc_type):
        """Resolve the serie_id for a document type at issuance time.

        A series chosen on the document wins over the journal pin, which
        wins over the newest active, communicated, non-recovery series.
        The document-level choice only applies to its own document type —
        never to RG receipts issued on settlement.
        """
        document.ensure_one()
        journal = document.journal_id
        code = journal[SERIES_FIELDS[doc_type]] or ""
        if doc_type in ("FT", "NC") and self.get_document_type(document) == doc_type:
            code = getattr(document, "l10n_pt_faturacerto_serie", "") or code
        candidates = self._series_candidates(document, doc_type)
        if code:
            matches = [serie for serie in candidates if serie.get("codigo") == code]
            if len(matches) != 1:
                raise exceptions.UserError(
                    self.env._(
                        "FaturaCerto series %(code)s for %(type)s on "
                        "%(doc)s is not an active, AT-communicated series; "
                        "check the series in FaturaCerto.",
                        code=code,
                        type=doc_type,
                        doc=document.display_name,
                    )
                )
            return int(matches[0]["id"])
        if not candidates:
            raise exceptions.UserError(
                self.env._(
                    "No active, AT-communicated %(type)s series exists in "
                    "FaturaCerto for company %(company)s; create and "
                    "communicate one first.",
                    type=doc_type,
                    company=document.company_id.display_name,
                )
            )
        candidates.sort(
            key=lambda serie: (serie.get("ano") or 0, serie.get("id") or 0),
            reverse=True,
        )
        return int(candidates[0]["id"])

    @staticmethod
    def _document_environment(document):
        return (
            getattr(document, "l10n_pt_faturacerto_environment", False)
            or document.company_id.l10n_pt_faturacerto_environment
        )

    # -- Remote document handling -------------------------------------------

    def _check_remote_result(self, document, result):
        mismatch = exceptions.UserError(
            self.env._(
                "FaturaCerto document %(remote)s does not match invoice "
                "%(invoice)s; reconcile it in FaturaCerto before posting "
                "again.",
                remote=(result.get("data") or {}).get("id")
                if isinstance(result, dict)
                else "?",
                invoice=document.display_name,
            )
        )
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, dict):
            raise mismatch
        doc_type = self.get_document_type(document)
        remote_id = data.get("id")
        if (
            data.get("tipo_documento") != doc_type
            or not isinstance(remote_id, int)
            or remote_id <= 0
        ):
            raise mismatch
        number = data.get("numero_completo")
        if not isinstance(number, str) or not number.strip():
            raise mismatch
        if data.get("data_emissao") != fields.Date.to_string(document.invoice_date):
            raise mismatch
        currency = document.currency_id
        for key, expected in (
            ("total_liquido_centimos", abs(document.amount_untaxed)),
            ("total_centimos", abs(document.amount_total)),
        ):
            try:
                value = float(data.get(key)) / 100
            except (TypeError, ValueError):
                raise mismatch from None
            if currency.compare_amounts(value, expected) != 0:
                raise mismatch
        return remote_id, number.strip()

    def _store_line_ids(self, document, result):
        """Persist remote line ids on the invoice lines, in payload order."""
        data = result.get("data") if isinstance(result, dict) else None
        remote_lines = data.get("linhas") if isinstance(data, dict) else None
        lines = self._prepare_document_lines(document)
        if (
            not isinstance(remote_lines, list)
            or len(remote_lines) != len(lines)
            or not all(isinstance(entry, dict) for entry in remote_lines)
        ):
            _logger.warning(
                "FaturaCerto returned %s lines for %s; remote line ids "
                "were not stored.",
                len(remote_lines) if isinstance(remote_lines, list) else "?",
                document.display_name,
            )
            return
        for line, entry in zip(lines, remote_lines, strict=True):
            if entry.get("id"):
                line.l10n_pt_faturacerto_linha_id = int(entry["id"])

    # -- HTTP transport ------------------------------------------------------

    def _request(
        self,
        company,
        environment,
        method,
        path,
        *,
        params=None,
        payload=None,
        expected_status=200,
        pdf=False,
        empresa_in_body=False,
        confirm_retry=False,
    ):
        base = BASE_URLS.get(environment)
        if not base:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto environment %(env)s on company "
                    "%(company)s is invalid.",
                    env=environment,
                    company=company.display_name,
                )
            )
        key = company.sudo().l10n_pt_faturacerto_api_key
        if not key:
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto API key is not configured on company %(company)s.",
                    company=company.display_name,
                )
            )
        params = dict(params or {})
        payload = dict(payload) if payload is not None else None
        empresa_id = company.sudo().l10n_pt_faturacerto_empresa_id
        if empresa_id:
            if empresa_in_body and payload is not None:
                payload["empresa_id"] = empresa_id
            else:
                params["empresa_id"] = empresa_id
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/pdf" if pdf else "application/json",
        }
        url = f"{base}/{path}"
        try:
            response = requests.request(
                method,
                url,
                headers=headers,
                params=params,
                json=payload,
                timeout=(5, 30),
                allow_redirects=False,
            )
        except requests.RequestException:
            if method == "POST":
                raise exceptions.UserError(
                    self.env._(
                        "FaturaCerto could not be reached while issuing "
                        "the document; it may already exist. Check "
                        "FaturaCerto before posting the invoice again."
                    )
                ) from None
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto service could not be reached. Try again later."
                )
            ) from None
        if (
            confirm_retry
            and response.status_code == 409
            and payload is not None
            and path.split("/")[0] in CONFIRM_409_PATHS
        ):
            payload["confirmar_hora_sistema"] = True
            return self._request(
                company,
                environment,
                method,
                path,
                params=params,
                payload=payload,
                expected_status=expected_status,
                pdf=pdf,
                empresa_in_body=empresa_in_body,
            )
        allowed = (
            expected_status
            if isinstance(expected_status, tuple)
            else (expected_status,)
        )
        if response.status_code not in allowed:
            raise exceptions.UserError(
                self._request_error_message(method, path, response)
            )
        if pdf:
            return response.content
        try:
            return response.json()
        except ValueError:
            if method == "POST":
                raise exceptions.UserError(
                    self.env._(
                        "FaturaCerto returned an unreadable response "
                        "while issuing the document; it may already "
                        "exist. Check FaturaCerto before posting the "
                        "invoice again."
                    )
                ) from None
            raise exceptions.UserError(
                self.env._("FaturaCerto returned an unexpected response.")
            ) from None

    def _request_error_message(self, method, path, response):
        status_code = response.status_code
        if status_code in (401, 403):
            return self.env._(
                "FaturaCerto rejected the request (HTTP %(status)s); "
                "check the API key, the environment and the company "
                "permissions.",
                status=status_code,
            )
        detail = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                detail = body.get("message") or ""
                errors = body.get("errors")
                if isinstance(errors, dict) and errors:
                    flat = "; ".join(
                        f"{key}: {', '.join(str(v) for v in values)}"
                        for key, values in errors.items()
                        if isinstance(values, list)
                    )
                    detail = f"{detail} {flat}".strip()
        except ValueError:
            _logger.debug(
                "FaturaCerto error body is not JSON: %r",
                getattr(response, "text", ""),
            )
        if method == "POST" and path == "documentos":
            return self.env._(
                "FaturaCerto did not confirm the document (HTTP "
                "%(status)s)%(detail)s. The document may already "
                "exist in FaturaCerto; reconcile it there before "
                "posting the invoice again.",
                status=status_code,
                detail=f": {detail}" if detail else "",
            )
        if status_code == 422 and detail:
            return self.env._(
                "FaturaCerto rejected the request (HTTP %(status)s): %(detail)s",
                status=status_code,
                detail=detail,
            )
        return self.env._(
            "The FaturaCerto request failed (HTTP %(status)s).",
            status=status_code,
        )
