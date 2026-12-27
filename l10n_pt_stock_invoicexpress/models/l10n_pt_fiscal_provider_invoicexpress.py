# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# Reference: https://github.com/bitmario/invoicexpress-api-python

from odoo import api, exceptions, models

# AT transport document type -> InvoiceXpress endpoint/document
# vocabulary. Guias are unvalued transport documents: lines go out at
# zero price, like the InvoiceXpress prior art.
TRANSPORT_DOC_TYPES = {
    "GT": "transport",
    "GR": "shipping",
    "GD": "devolution",
}
INVOICEXPRESS_CREDENTIAL_FIELDS = {
    "invoicexpress_account_name",
    "invoicexpress_api_key",
    "invoicexpress_test_account_name",
    "invoicexpress_test_api_key",
}


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderInvoiceXpress(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    # -- Automatic operation type configuration ------------------------------

    def _update_default_doctype(self):
        # When an InvoiceXpress account record gains credentials, apply
        # it to the outgoing operation types of the companies linked to
        # it that have no fiscal configuration yet. Fiscal providers only
        # apply to Portuguese companies.
        providers = self.filtered(
            lambda p: p.code == "invoicexpress" and p._has_invoicexpress_account()
        )
        for provider in providers:
            companies = self.env["res.company"].search(
                [
                    ("invoicexpress_provider_id", "=", provider.id),
                    ("account_fiscal_country_id.code", "=", "PT"),
                ]
            )
            pick_types_todo = self.env["stock.picking.type"].search(
                [
                    ("company_id", "in", companies.ids),
                    ("l10n_pt_doc_provider_id", "=", False),
                    ("code", "=", "outgoing"),
                ]
            )
            for picktype in pick_types_todo:
                picktype.write(
                    {
                        "l10n_pt_doc_provider_id": provider.id,
                        "l10n_pt_doc_type": "GT",
                    }
                )

    @api.model_create_multi
    def create(self, vals_list):
        res = super().create(vals_list)
        if any(
            INVOICEXPRESS_CREDENTIAL_FIELDS.intersection(vals) for vals in vals_list
        ):
            res._update_default_doctype()
        return res

    def write(self, vals):
        res = super().write(vals)
        if INVOICEXPRESS_CREDENTIAL_FIELDS.intersection(vals):
            self._update_default_doctype()
        return res

    # -- Document type ------------------------------------------------------

    def _transport_document_type(self, picking):
        """AT transport code for a picking, or False when unsupported.

        The picking's stored type decides — the snapshot already
        carries the operation type's pin or a manual override, and the
        issuance pre-flight guarantees it is set. Only the types
        InvoiceXpress issues through its transports/shippings/
        devolutions endpoints qualify.
        """
        picking.ensure_one()
        doc_type = picking.l10n_pt_doc_type
        return doc_type if doc_type in TRANSPORT_DOC_TYPES else False

    # -- l10n_pt.fiscal.provider contract (stock sources) --------------------

    def _is_available(self, record):
        if self.code != "invoicexpress":
            return super()._is_available(record)
        # ``record`` is the fiscal configuration record: an
        # ``account.journal`` for invoices/receipts or a
        # ``stock.picking.type`` for transport documents. Operation
        # types carry no journal type/country, so availability is the
        # company fiscal country plus the API credentials; the document
        # type check happens at issuance.
        if record._name == "stock.picking.type":
            company = record.company_id.sudo()
            provider = self._get_provider("invoicexpress", company=record.company_id)
            return bool(
                company.account_fiscal_country_id.code == "PT"
                and provider
                and provider._has_invoicexpress_account()
            )
        return super()._is_available(record)

    def _get_document_type(self, document):
        if self.code != "invoicexpress":
            return super()._get_document_type(document)
        if document._name == "stock.picking":
            # Derivation input for the picking snapshot: the operation
            # type's pin is the default document type, nothing else.
            # What actually gets issued is whatever the picking carries
            # — the snapshot or a manual override — resolved through
            # ``_transport_document_type`` at issuance time. The two
            # directions must not share one implementation or the
            # derivation becomes circular.
            doc_type = document.picking_type_id.l10n_pt_doc_type
            return doc_type if doc_type in TRANSPORT_DOC_TYPES else False
        return super()._get_document_type(document)

    def _supports_document_series(self, document):
        if self.code == "invoicexpress" and document._name == "stock.picking":
            return True
        return super()._supports_document_series(document)

    def _check_document_before_issue(self, document):
        if self.code != "invoicexpress":
            return super()._check_document_before_issue(document)
        if document._name != "stock.picking":
            return super()._check_document_before_issue(document)
        document.ensure_one()
        if not document.partner_id.country_id:
            raise exceptions.UserError(
                self.env._("Please set the country of the partner.")
            )
        if not self._transport_document_type(document):
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress issues only transport documents "
                    "(GT/GR/GD) on deliveries; %(type)s is not "
                    "supported on operation type %(ptype)s.",
                    type=(document.l10n_pt_doc_type or self.env._("none")),
                    ptype=document.picking_type_id.display_name,
                )
            )
        document._validate_invoicexpress_tax_exemption()
        document._validate_invoicexpress_addresses()
        if document._l10n_pt_doc_series_for(document.l10n_pt_doc_type):
            # Surface series problems before the remote call — the
            # live revalidation runs again inside the payload build.
            self._resolve_document_sequence_id(document)

    def _create_fiscal_document(self, document):
        if self.code != "invoicexpress":
            return super()._create_fiscal_document(document)
        if document._name != "stock.picking":
            return super()._create_fiscal_document(document)
        picking = document
        picking.ensure_one()
        picking.check_access("write")
        if picking.l10n_pt_doc_provider_id != self:
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not assigned to the "
                    "InvoiceXpress provider.",
                    doc=picking.display_name,
                )
            )
        if picking.state != "done":
            raise exceptions.UserError(
                self.env._(
                    "Validate the delivery before issuing the "
                    "InvoiceXpress transport document."
                )
            )
        # ``_check_document_before_issue`` already ran in
        # ``l10n_pt_create_document`` — calling it again here would
        # repeat the live sequence lookup.
        doc_type = self._transport_document_type(picking)
        doctype = TRANSPORT_DOC_TYPES[doc_type]
        # Freeze the account credentials for this issuance: creation
        # and finalization must hit the same InvoiceXpress account.
        config = self._get_config(picking.picking_type_id)
        payload = picking._prepare_invoicexpress_vals()
        response = self._call(
            config, f"{doctype}s.json", "POST", payload=payload
        ).json()
        values = response.get(doctype)
        remote_id = values and values.get("id")
        if not remote_id:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response "
                    "is missing the document id."
                )
            )
        permalink = values.get("permalink")
        response1 = self._call(
            config,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={doctype: {"state": "finalized"}},
        ).json()
        values1 = response1.get(doctype)
        seqnum = values1 and values1.get("inverted_sequence_number")
        if not seqnum:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response"
                    " is missing a sequence number."
                )
            )
        # ``additional`` moves the picking's document pointer to the
        # newest guia; the registry keeps every issued document.
        number = f"{doc_type} {seqnum}"
        picking._l10n_pt_store_document(
            remote_id,
            number,
            additional=True,
            extra={"invoicexpress_issued_account": config["account_name"].lower()},
        )
        picking._l10n_pt_record_issued_transport(
            self.code,
            config["account_name"].lower(),
            doc_type,
            remote_id,
            number,
            preview_url=permalink,
        )

    def _invoicexpress_verification_target(self, source, fiscal_document):
        if (
            self.code == "invoicexpress"
            and source._name == "stock.picking"
            and fiscal_document.document_kind == "transport"
        ):
            return source.picking_type_id, TRANSPORT_DOC_TYPES.get(
                fiscal_document.doc_type
            )
        return super()._invoicexpress_verification_target(source, fiscal_document)

    def _cancel_fiscal_document_row(self, fiscal_document):
        if self.code != "invoicexpress":
            return super()._cancel_fiscal_document_row(fiscal_document)
        picking = fiscal_document._get_source_record()
        if not picking or picking._name != "stock.picking":
            return super()._cancel_fiscal_document_row(fiscal_document)
        config = self._invoicexpress_historical_config(
            picking.picking_type_id,
            picking,
            fiscal_document.doc_remote_id,
            fiscal_document=fiscal_document,
            require_account=True,
        )
        self._annul_transport_document(config, fiscal_document)

    def _annul_transport_document(self, config, fiscal_document):
        """Void one transport document on InvoiceXpress; idempotent.

        Guide documents only transition ``final`` → ``canceled`` through
        ``change-state``; the reason is mandatory, like on invoices.
        """
        doctype = TRANSPORT_DOC_TYPES.get(fiscal_document.doc_type)
        remote_id = fiscal_document.doc_remote_id
        if not doctype or not remote_id:
            return
        if self._remote_document_status(config, doctype, remote_id) == "canceled":
            fiscal_document._record_cancellation()
            return
        reason = self._l10n_pt_cancel_reason()
        self._call(
            config,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={doctype: {"state": "canceled", "message": reason}},
        )
        fiscal_document._record_cancellation()

    def _annul_unregistered_document(self, document):
        # The remote guide still exists when the registry write failed
        # after issuance; void it from the picking's document pointer.
        if self.code != "invoicexpress":
            return super()._annul_unregistered_document(document)
        if document._name != "stock.picking":
            return super()._annul_unregistered_document(document)
        document.ensure_one()
        remote_id = document.l10n_pt_doc_id
        if not remote_id:
            return
        doc_type = self._transport_document_type(document)
        doctype = TRANSPORT_DOC_TYPES.get(doc_type)
        if not doctype:
            # The remote document exists but its type cannot be mapped —
            # refusing beats silently orphaning it on the provider.
            raise exceptions.UserError(
                self.env._(
                    "Cannot cancel the remote document of %(doc)s: %(type)s "
                    "is not a supported InvoiceXpress transport type.",
                    doc=document.display_name,
                    type=(doc_type or self.env._("none")),
                )
            )
        config = self._invoicexpress_historical_config(
            document.picking_type_id, document, remote_id, require_account=True
        )
        if self._remote_document_status(config, doctype, remote_id) == "canceled":
            return
        reason = self._l10n_pt_cancel_reason()
        self._call(
            config,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={doctype: {"state": "canceled", "message": reason}},
        )

    def _get_fiscal_document_pdf(self, document, remote_id=None):
        if self.code != "invoicexpress":
            return super()._get_fiscal_document_pdf(document, remote_id=remote_id)
        if document._name != "stock.picking":
            return super()._get_fiscal_document_pdf(document, remote_id=remote_id)
        picking = document
        picking.ensure_one()
        picking.check_access("read")
        remote_id = remote_id or picking.l10n_pt_doc_id
        if picking.l10n_pt_doc_provider_id.code != "invoicexpress" or not remote_id:
            return
        if not self._transport_document_type(picking):
            return
        config = self._invoicexpress_historical_config(
            picking.picking_type_id, picking, remote_id, require_account=True
        )
        return self._fetch_document_pdf(config, remote_id)
