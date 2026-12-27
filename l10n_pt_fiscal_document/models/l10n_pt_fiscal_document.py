# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import os

from odoo import api, exceptions, fields, models
from odoo.fields import Domain
from odoo.tools import format_date


class L10nPtFiscalDocument(models.Model):
    _name = "l10n_pt.fiscal.document"
    _description = "Reported Fiscal Document"
    _order = "date desc, id desc"
    _check_company_auto = True

    provider = fields.Char(required=True, readonly=True)
    provider_account = fields.Char(
        string="Issuing Account", required=True, readonly=True
    )
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
    )
    doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        string="Document Type",
        required=True,
    )
    document_kind = fields.Selection(
        selection=[
            ("invoice", "Invoice"),
            ("receipt", "Receipt"),
            ("transport", "Transport"),
            ("commercial", "Commercial"),
            ("other", "Other"),
        ],
        required=True,
        index=True,
        help="Normalized document family, set by the adapter at "
        "registration so consumers can filter without knowing the "
        "provider's doc_type vocabulary.",
    )
    doc_remote_id = fields.Char(
        string="Provider Document ID",
        required=True,
        help="Identifier assigned by the provider to this document, "
        "not its legal document number.",
    )
    name = fields.Char(string="Document Number")
    atcud = fields.Char()
    state = fields.Selection(
        selection=[
            ("done", "Done"),
            ("cancel", "Cancelled"),
        ],
        default="done",
        required=True,
    )
    cancel_reason = fields.Char(
        string="Cancellation Reason",
        copy=False,
        help="Reason sent to the provider when the document is "
        "cancelled; kept for audit.",
    )
    date = fields.Date()
    currency_id = fields.Many2one(
        "res.currency",
        required=True,
        default=lambda self: self.env.company.currency_id,
    )
    amount_total = fields.Monetary(string="Total")
    environment = fields.Char(
        help="Provider environment the document was issued in, "
        "e.g. sandbox or production.",
    )
    external_reference = fields.Char(
        help="Idempotency key sent to the provider at issuance, used "
        "to correlate the registry row with the provider's records "
        "and audit which payload produced the document.",
    )
    pdf_attachment_id = fields.Many2one(
        "ir.attachment",
        string="PDF",
        readonly=True,
        copy=False,
        help="PDF attachment of the fiscal document.",
    )
    preview_url = fields.Char(
        string="Preview URL",
        readonly=True,
        copy=False,
        help="Link to the document on the provider's website. "
        "The Preview action opens it when no PDF is attached.",
    )
    source_model = fields.Char(readonly=True)
    source_id = fields.Many2oneReference(model_field="source_model", readonly=True)
    source_move_id = fields.Many2one(
        "account.move", compute="_compute_account_sources", store=True, precompute=True
    )
    source_payment_id = fields.Many2one(
        "account.payment",
        compute="_compute_account_sources",
        store=True,
        precompute=True,
    )

    _source_index = models.Index("(source_model, source_id)")

    # Provider document IDs can repeat across accounts.
    _unique_remote_document = models.Constraint(
        "UNIQUE(company_id, provider, provider_account, doc_type, doc_remote_id)",
        "A fiscal document is registered only once per provider account.",
    )

    @api.depends("source_model", "source_id")
    def _compute_account_sources(self):
        self._compute_source_link("source_move_id")
        self._compute_source_link("source_payment_id")

    def _compute_source_link(self, field_name):
        model = self._fields[field_name].comodel_name
        linked = self.filtered(lambda document: document.source_model == model)
        existing = set(self.env[model].browse(linked.mapped("source_id")).exists().ids)
        (self - linked)[field_name] = False
        for document in linked:
            document[field_name] = (
                document.source_id if document.source_id in existing else False
            )

    @api.model
    def _selection_l10n_pt_doc_type(self):
        return self.env["l10n_pt.fiscal.series.family"]._selection_l10n_pt_doc_type()

    @api.model
    def _source_domain(self, sources):
        return Domain("source_model", "=", sources._name) & Domain(
            "source_id", "in", sources.ids
        )

    def _get_source_record(self):
        self.ensure_one()
        if (
            self.source_id
            and self.source_model in self._source_models()
            and self.source_model in self.env
        ):
            return self.env[self.source_model].browse(self.source_id).exists()
        return False

    def _source_models(self):
        return ("account.move", "account.payment")

    @api.model
    @api.private
    def create_fiscal_doc(self, vals, source=None, *, backfill=False):
        """Register prepared values once per issuing account and remote ID."""
        company_id = vals.get("company_id") or self.env.company.id
        if not self.env.su and company_id not in self.env.companies.ids:
            raise exceptions.AccessError(
                self.env._("You cannot register a fiscal document for this company.")
            )
        documents = self.sudo()
        document = documents.search(
            [
                ("company_id", "=", company_id),
                ("provider", "=", vals["provider"]),
                ("provider_account", "=", vals["provider_account"]),
                ("doc_type", "=", vals.get("doc_type")),
                ("doc_remote_id", "=", vals.get("doc_remote_id")),
            ],
            limit=1,
        )
        if document:
            if not backfill:
                document._check_and_link_replayed_document(source, vals)
            return document
        vals = dict(
            vals,
            company_id=company_id,
            source_model=source._name if source else False,
            source_id=source.id if source else False,
        )
        vals.pop("related_ref", None)
        return documents.create(vals)

    def _check_and_link_replayed_document(self, source, vals):
        """Reject a conflicting replay or link an unlinked registry row."""
        document_kind = vals.get("document_kind")
        if self.document_kind != document_kind:
            raise exceptions.UserError(
                self.env._(
                    "The provider returned a %(kind)s document already "
                    "registered as %(other)s.",
                    kind=document_kind,
                    other=self.document_kind,
                )
            )
        if self.state != "done":
            raise exceptions.UserError(
                self.env._(
                    "The provider returned a fiscal document that was already "
                    "cancelled."
                )
            )
        if (
            source
            and self.source_model
            and (self.source_model, self.source_id) != (source._name, source.id)
        ):
            raise exceptions.UserError(
                self.env._(
                    "The provider returned a fiscal document linked to "
                    "another document."
                )
            )
        if source and not self.source_model:
            repair = {"source_model": source._name, "source_id": source.id}
            if vals.get("preview_url"):
                repair["preview_url"] = vals["preview_url"]
            self.write(repair)

    def _create_pdf_attachment(self, name, content, *, owner=None, res_field=False):
        """Create and link the PDF using the caller's attachment access rights."""
        self.ensure_one()
        if not isinstance(content, bytes) or not content.startswith(b"%PDF-"):
            raise exceptions.UserError(
                self.env._("The legal document PDF is unavailable. Try again later.")
            )
        owner = owner or self
        company = self.company_id
        if "company_id" in owner._fields and owner.company_id:
            company = owner.company_id
        values = {
            "name": name,
            "res_model": owner._name,
            "res_id": owner.id,
            "res_field": res_field,
            "company_id": company.id,
            "type": "binary",
            "public": False,
            "access_token": False,
            "mimetype": "application/pdf",
            "raw": content,
        }
        attachment = self.env["ir.attachment"].create(values)
        # The registry is read-only for ordinary users; link only the PDF
        # just created.
        self.sudo().pdf_attachment_id = attachment
        return attachment

    def _record_cancellation(self):
        """Record a confirmed cancellation without contacting the provider."""
        cancelled = self.filtered(lambda doc: doc.state == "done")
        cancelled.write({"state": "cancel", "preview_url": False})
        cancelled._invalidate_cancelled_pdf()

    def _invalidate_cancelled_pdf(self, extra_attachments=None):
        """Detach the pre-annulment PDF from a cancelled document row.

        Annulment invalidates the PDF issued before it. The original
        attachment is kept as an audit artifact, but it is detached from
        the source document's PDF slot, removed from the form preview and
        unlinked from the registry row so no print or download path can
        keep serving it as the current fiscal document.
        """
        today = format_date(self.env, fields.Date.context_today(self))
        renamed_attachment_ids = set()
        extra_attachments = extra_attachments or {}
        for document in self:
            attachments = document.pdf_attachment_id
            if extra := extra_attachments.get(document.id):
                attachments |= extra
            related = document._get_source_record()
            # Mirror core's field-backed attachment detach: this lifecycle
            # bookkeeping must not depend on direct attachment ACLs. The
            # affected records and values are fixed by the cancelled row.
            attachments_to_rename = attachments.filtered(
                lambda attachment: attachment.id not in renamed_attachment_ids
            )
            for attachment in attachments_to_rename.sudo():
                if attachment.res_field:
                    attachment.res_field = False
                attachment_name, attachment_extension = os.path.splitext(
                    attachment.name
                )
                attachment.name = self.env._(
                    "%(attachment_name)s (detached by %(user)s on "
                    "%(date)s)%(attachment_extension)s",
                    attachment_name=attachment_name,
                    attachment_extension=attachment_extension,
                    user=self.env.user.name,
                    date=today,
                )
            renamed_attachment_ids.update(attachments_to_rename.ids)
            # Unpinning the invalidated PDF is part of the same lifecycle
            # write; it never writes user-supplied data to the source.
            if (
                related
                and "message_main_attachment_id" in related._fields
                and related.message_main_attachment_id.id in attachments.ids
            ):
                related.sudo().message_main_attachment_id = False
            document.pdf_attachment_id = False

    def action_open_related_document(self):
        """Open the Odoo document this fiscal document was issued from."""
        self.ensure_one()
        self.check_access("read")
        related = self._get_source_record()
        if not related:
            return {"type": "ir.actions.act_window_close"}
        related.check_access("read")
        return related._get_records_action(name=related.display_name, view_mode="form")

    def action_preview(self):
        """Open the fiscal document PDF, falling back to the
        provider-side preview URL when no PDF was downloaded."""
        self.ensure_one()
        self.check_access("read")
        attachment = self.pdf_attachment_id
        if attachment:
            return {
                "type": "ir.actions.act_url",
                "url": f"/web/content/{attachment.id}?download=true",
                "target": "self",
            }
        if self.preview_url:
            return {
                "type": "ir.actions.act_url",
                "url": self.preview_url,
                "target": "new",
            }
        raise exceptions.UserError(
            self.env._("No PDF is available for %(doc)s.", doc=self.display_name)
        )
