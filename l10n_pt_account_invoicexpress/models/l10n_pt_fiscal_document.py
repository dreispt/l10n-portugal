# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re

from odoo import exceptions, models


class L10nPtFiscalDocument(models.Model):
    _inherit = "l10n_pt.fiscal.document"

    def action_invoicexpress_verify_issuing_account(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise exceptions.AccessError(
                self.env._(
                    "Only system administrators can verify the issuing "
                    "InvoiceXpress account."
                )
            )
        self.check_access("write")
        self.lock_for_update()
        if (
            self.provider != "invoicexpress"
            or self.provider_account != "-"
            or self.state not in ("done", "cancel")
            or not re.fullmatch(r"[0-9]+", self.doc_remote_id or "")
        ):
            raise exceptions.UserError(
                self.env._(
                    "Only an issued legacy InvoiceXpress fiscal document "
                    "can be verified."
                )
            )
        source = self._get_source_record()
        if not source or source._name not in (
            "account.move",
            "account.payment",
            "stock.picking",
        ):
            raise exceptions.UserError(
                self.env._("This fiscal document has no supported source record.")
            )
        source.check_access("read")
        if source.company_id != self.company_id:
            raise exceptions.UserError(
                self.env._(
                    "The fiscal document and its source belong to different companies."
                )
            )
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider(
            "invoicexpress", company=self.company_id
        )
        carrier, doctype = provider._invoicexpress_verification_target(source, self)
        if not carrier or not doctype:
            raise exceptions.UserError(
                self.env._(
                    "This fiscal document type cannot be verified in InvoiceXpress."
                )
            )
        config = provider._invoicexpress_historical_config(
            carrier, source, self.doc_remote_id, fiscal_document=self
        )
        account = config["account_name"].lower()
        if self.search_count(
            [
                ("provider", "=", "invoicexpress"),
                ("provider_account", "=", account),
                ("company_id", "=", self.company_id.id),
                ("doc_type", "=", self.doc_type),
                ("doc_remote_id", "=", self.doc_remote_id),
            ],
            limit=1,
        ):
            raise exceptions.UserError(
                self.env._(
                    "This InvoiceXpress document is already registered for "
                    "the connected account."
                )
            )
        response = provider._call(
            config, f"{doctype}s/{self.doc_remote_id}.json", raise_errors=False
        )
        values = None
        if response.status_code == 200:
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    values = payload.get(doctype)
            except ValueError:
                pass
        if (
            not isinstance(values, dict)
            or str(values.get("id")) != self.doc_remote_id
            or values.get("status")
            not in ("final", "sent", "settled", "canceled", "annulled")
            or (
                self.state == "cancel"
                and values.get("status") not in ("canceled", "annulled")
            )
            or not values.get("inverted_sequence_number")
            or self.name != f"{self.doc_type} {values['inverted_sequence_number']}"
        ):
            raise exceptions.UserError(
                self.env._(
                    "The document returned by the connected InvoiceXpress "
                    "account does not match this fiscal record."
                )
            )
        self.provider_account = account
        return {"type": "ir.actions.client", "tag": "reload"}
