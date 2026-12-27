# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging

import requests

from odoo import api, exceptions, fields, models
from odoo.fields import Domain

from ..exceptions import L10nPtPdfDownloadError, L10nPtPdfPendingError

_logger = logging.getLogger(__name__)


class L10nPtFiscalProviderMixin(models.AbstractModel):
    """Fields and actions for models backed by a legal document provider."""

    _name = "l10n_pt.fiscal.provider.mixin"
    _description = "Legal Document Mixin"

    l10n_pt_doc_provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="Legal Document Provider",
        ondelete="restrict",
        compute="_compute_l10n_pt_doc_provider_id",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_pt_doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        string="Document Type",
        compute="_compute_l10n_pt_doc_type",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_pt_doc_id = fields.Char(string="Legal Document ID", copy=False, readonly=True)
    l10n_pt_doc_number = fields.Char(
        string="Legal Document Number", copy=False, readonly=True
    )
    l10n_pt_doc_cancel_reason = fields.Char(
        string="Cancellation Reason", copy=False, readonly=True
    )
    l10n_pt_doc_cancelled_by = fields.Many2one(
        "res.users", string="Cancelled By", copy=False, readonly=True
    )
    l10n_pt_doc_cancelled_date = fields.Datetime(
        string="Cancellation Date", copy=False, readonly=True
    )
    l10n_pt_doc_enabled = fields.Boolean(compute="_compute_l10n_pt_doc_enabled")
    l10n_pt_doc_series_id = fields.Many2one(
        "l10n_pt.fiscal.series",
        string="Document Series",
        copy=False,
        ondelete="restrict",
        check_company=True,
        help="Fiscal series the document is issued on. Empty uses the "
        "provider default resolution.",
    )
    l10n_pt_doc_series_enabled = fields.Boolean(
        compute="_compute_l10n_pt_doc_series_enabled"
    )
    l10n_pt_fiscal_document_ids = fields.Many2many(
        "l10n_pt.fiscal.document",
        string="Fiscal Documents",
        compute="_compute_l10n_pt_fiscal_document_ids",
        compute_sudo=False,
    )
    l10n_pt_fiscal_document_count = fields.Integer(
        compute="_compute_l10n_pt_fiscal_document_count"
    )
    l10n_pt_pdf_uncertified = fields.Boolean(
        compute="_compute_l10n_pt_pdf_uncertified",
        help="Reports for this record render an uncertified copy: a "
        "fiscal document exists but its certified PDF was never stored.",
    )

    def _compute_l10n_pt_doc_provider_id(self):
        # Set the provider record; extending models override this
        self.l10n_pt_doc_provider_id = False

    @api.model
    def _selection_l10n_pt_doc_type(self):
        return self.env["l10n_pt.fiscal.series.family"]._selection_l10n_pt_doc_type()

    @api.depends("l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_type(self):
        for doc in self:
            provider = doc._l10n_pt_provider()
            doc.l10n_pt_doc_type = provider is not None and provider._get_document_type(
                doc
            )

    @api.depends("l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_enabled(self):
        # Base floor: a provider is selected. Extending models restrict
        # this further — e.g. account.move requires the journal's
        # provider to also be configured (journal.l10n_pt_doc_enabled).
        for doc in self:
            provider = doc.l10n_pt_doc_provider_id
            doc.l10n_pt_doc_enabled = bool(provider and provider.active)

    @api.depends("l10n_pt_doc_enabled", "l10n_pt_doc_provider_id", "l10n_pt_doc_type")
    def _compute_l10n_pt_doc_series_enabled(self):
        for doc in self:
            provider = doc._l10n_pt_provider()
            doc.l10n_pt_doc_series_enabled = bool(
                doc.l10n_pt_doc_enabled
                and provider is not None
                and provider._supports_document_series(doc)
            )

    @api.depends("l10n_pt_doc_id")
    @api.depends_context("uid", "company", "allowed_company_ids")
    def _compute_l10n_pt_fiscal_document_ids(self):
        registry = self.env["l10n_pt.fiscal.document"]
        by_source = (
            self._l10n_pt_fiscal_documents().grouped("source_id")
            if registry.has_access("read")
            else {}
        )
        for doc in self:
            doc.l10n_pt_fiscal_document_ids = by_source.get(doc.id, registry.browse())

    @api.depends("l10n_pt_fiscal_document_ids")
    @api.depends_context("uid", "company", "allowed_company_ids")
    def _compute_l10n_pt_fiscal_document_count(self):
        for doc in self:
            doc.l10n_pt_fiscal_document_count = len(doc.l10n_pt_fiscal_document_ids)

    def _l10n_pt_provider(self):
        self.ensure_one()
        provider = self.l10n_pt_doc_provider_id
        if provider and provider.code in provider._provider_codes():
            return provider

    def l10n_pt_create_document(self):
        for doc in self.filtered("l10n_pt_doc_enabled"):
            if not doc.l10n_pt_doc_type:
                raise exceptions.UserError(
                    self.env._(
                        "Document %(doc)s is missing the legal document type!",
                        doc=doc.display_name,
                    )
                )
            provider = doc._l10n_pt_provider()
            if provider is None:
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s is not installed.",
                        code=doc.l10n_pt_doc_provider_id.code,
                    )
                )
            provider._check_document_before_issue(doc)
            ordinal = doc._l10n_pt_next_issuance_ordinal()
            provider.with_context(
                l10n_pt_issuance_ordinal=ordinal
            )._create_fiscal_document(
                doc.with_context(l10n_pt_issuance_ordinal=ordinal)
            )

    def _l10n_pt_next_issuance_ordinal(self):
        """Ordinal of the next issuance intent for this record.

        Registry rows roll back with a failed transaction, so a retried
        attempt recomputes the same ordinal and a deliberate additional
        document gets the next one. Every row counts — a cancelled
        document already consumed its ordinal.
        """
        self.ensure_one()
        return len(self._l10n_pt_fiscal_documents()) + 1

    def _prepare_fiscal_doc_values(
        self,
        provider,
        provider_account,
        doc_type,
        remote_id,
        number,
        *,
        document_kind,
        preview_url=None,
    ):
        """Prepare common registry values for this source's issued document."""
        self.ensure_one()
        currency = self.currency_id if "currency_id" in self._fields else False
        return {
            "provider": provider,
            "provider_account": provider_account,
            "company_id": self.company_id.id,
            "currency_id": (currency or self.company_id.currency_id).id,
            "doc_type": doc_type,
            "doc_remote_id": str(remote_id or "").strip(),
            "document_kind": document_kind,
            "name": number,
            "state": "done",
            "pdf_attachment_id": False,
            "environment": False,
            "preview_url": preview_url or False,
        }

    def _l10n_pt_store_document(
        self, remote_id, number, *, extra=None, additional=False
    ):
        """Store the issued document identity; the only sanctioned write path.

        Providers call this once the provider API has created the legal
        document. ``extra`` carries provider-specific fields (environment,
        series scope, ...) written in the same transaction. The provider
        document link lives on the fiscal document registry row
        (``preview_url``), not on the source record.

        ``additional`` is for sources that can carry several legal
        documents (e.g. several transport guias per delivery): the
        pointer then moves to the newest document instead of refusing
        the relink.
        """
        self.ensure_one()
        self.check_access("write")
        if not remote_id or number is None or not str(number).strip():
            raise exceptions.UserError(
                self.env._(
                    "The legal document on %(doc)s is missing its "
                    "identifier or number.",
                    doc=self.display_name,
                )
            )
        number = str(number).strip()
        if self.l10n_pt_doc_id and not additional:
            raise exceptions.UserError(
                self.env._(
                    "%(doc)s already carries legal document "
                    "%(number)s; it cannot be relinked.",
                    doc=self.display_name,
                    number=self.l10n_pt_doc_number or self.l10n_pt_doc_id,
                )
            )
        self.write(
            {
                "l10n_pt_doc_id": remote_id,
                "l10n_pt_doc_number": number,
                **(extra or {}),
            }
        )

    def _l10n_pt_store_cancel_audit(self):
        """Record who voided the legal document and why.

        Called once the provider confirmed the remote annulment; the
        reason travels in the context as ``l10n_pt_doc_cancel_reason``
        when the cancel wizard collected it.
        """
        self.ensure_one()
        self.write(
            {
                "l10n_pt_doc_cancel_reason": self.env.context.get(
                    "l10n_pt_doc_cancel_reason"
                )
                or False,
                "l10n_pt_doc_cancelled_by": self.env.user.id,
                "l10n_pt_doc_cancelled_date": fields.Datetime.now(),
            }
        )

    def _l10n_pt_check_document_issued(self):
        """Raise when no legal document was issued for this record yet."""
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            raise exceptions.UserError(
                self.env._(
                    "The legal document has not been issued. "
                    "Issue it before printing or sending it."
                )
            )

    def _l10n_pt_poll_document_pdf(self):
        """Bounded best-effort fetch of the provider PDF after issuance.

        Providers render PDFs asynchronously, so the standard pending
        signal is retried briefly. Expected download failures are tolerated;
        attachment storage failures propagate.
        """
        self.ensure_one()

        try:
            return self.env["l10n_pt.fiscal.provider"]._l10n_pt_retry_pdf_operation(
                self._l10n_pt_ensure_document_pdf,
                raise_pending=False,
            )
        except L10nPtPdfDownloadError as error:
            _logger.info(
                "Provider PDF unavailable for %s: %s", self.display_name, error
            )
            return None

    def _l10n_pt_fetch_document_pdf(self, remote_id=None):
        """Download PDF bytes, reporting expected provider failures separately.

        ``remote_id`` overrides the document pointer for sources carrying
        several legal documents.
        """
        self.ensure_one()
        # Issued-document operations resolve the issuer from the
        # registry first: live config may have moved to another
        # provider since the document was issued.
        remote_id = remote_id or self.l10n_pt_doc_id
        provider = self._l10n_pt_registry_provider(remote_id=remote_id, fallback=True)
        if provider is None:
            code = (
                self._l10n_pt_registry_code(remote_id=remote_id)
                or self.l10n_pt_doc_provider_id.code
            )
            raise L10nPtPdfDownloadError(
                self.env._(
                    "The legal document provider %(code)s is not installed. "
                    "Reinstall it to retrieve the PDF.",
                    code=code or "?",
                )
            )
        try:
            content = provider._get_fiscal_document_pdf(self, remote_id=remote_id)
        except (
            L10nPtPdfPendingError,
            exceptions.AccessError,
            exceptions.ValidationError,
        ):
            raise
        except exceptions.UserError as error:
            raise L10nPtPdfDownloadError(str(error)) from error
        except requests.RequestException:
            content = None
        if not isinstance(content, bytes) or not content.startswith(b"%PDF-"):
            raise L10nPtPdfDownloadError(
                self.env._("The legal document PDF is unavailable. Try again later.")
            )
        return content

    def _l10n_pt_create_pdf_attachment(self, name, content, res_field=False):
        """Store provider PDF bytes as an attachment on this record."""
        self.ensure_one()
        return self.env["ir.attachment"].create(
            {
                "name": name,
                "res_model": self._name,
                "res_id": self.id,
                "res_field": res_field,
                "mimetype": "application/pdf",
                "raw": content,
            }
        )

    def _l10n_pt_set_main_attachment(self, attachment):
        """Pin the certified PDF as the record's main attachment.

        Field-backed attachments (``res_field`` set) are hidden from
        plain attachment searches, so the chatter preview only shows
        the PDF when it is explicitly registered as the main one;
        otherwise it stays invisible until the web client happens to
        auto-heal it on some later form load.
        """
        if (
            hasattr(self, "_message_set_main_attachment_id")
            and self.message_main_attachment_id != attachment
        ):
            self._message_set_main_attachment_id(attachment, force=True)

    def _l10n_pt_refresh_fiscal_document_pdf(self):
        """Re-download the provider PDF after a remote state change.

        Annulment makes the provider regenerate the document (e.g.
        FaturaCerto marks it as cancelled); the annulled copy is stored
        as a new attachment so the issued-version PDF stays untouched
        and prints and the registry never serve the pre-annulment
        version. Best-effort: a fetch failure only logs — the remote
        transition already succeeded — except provider UserErrors
        (e.g. the annulled PDF still generating), which warn the user
        without rolling back the cancel.
        """
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            return
        try:
            with self.env.cr.savepoint():
                provider = self._l10n_pt_registry_provider(
                    remote_id=self.l10n_pt_doc_id, fallback=True
                )
                if provider is None:
                    return
                if not provider._fetch_pdf_on_cancel(self):
                    return
                document = self._l10n_pt_fiscal_documents(
                    remote_id=str(self.l10n_pt_doc_id)
                )[:1]
                if not document:
                    return
                content = provider._get_fiscal_document_pdf(self)
                if not (isinstance(content, bytes) and content.startswith(b"%PDF-")):
                    return
                # The annulled PDF is stored as a new plain attachment —
                # never overwriting the issued-version copy — because
                # field-backed files (res_field set, e.g.
                # invoice_pdf_report_file) are hidden from attachment
                # searches and would leave the chatter preview showing
                # the pre-annulment copy.
                attachment = document.with_env(self.env)._create_pdf_attachment(
                    "%s.pdf" % (document.name or self.display_name), content, owner=self
                )
                # The form preview shows the record's main attachment;
                # point it at the annulled copy.
                self._l10n_pt_set_main_attachment(attachment)
        except exceptions.UserError as error:
            # The annulment already succeeded remotely and locally;
            # raising here would roll the cancel back. Warn the user
            # instead — the annulled PDF is still generating and is
            # fetched on demand by Print/Download.
            self.env.user.partner_id._bus_send(
                "account_notification",
                {
                    "type": "warning",
                    "title": self.env._("Legal document PDF pending"),
                    "message": str(error),
                    "action_button": {
                        "name": self.env._("Open"),
                        "action_name": self.display_name,
                        "model": self._name,
                        "res_ids": self.ids,
                    },
                },
            )
        except Exception as error:  # noqa: BLE001 - best-effort refresh
            _logger.info(
                "Provider PDF refresh failed for %s: %s",
                self.display_name,
                error,
            )

    def _l10n_pt_fiscal_document_button_domain(self):
        return self.env["l10n_pt.fiscal.document"]._source_domain(self)

    def action_view_l10n_pt_fiscal_documents(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Fiscal Documents"),
            "res_model": "l10n_pt.fiscal.document",
            "view_mode": "list,form",
            "domain": list(
                self._l10n_pt_fiscal_document_button_domain()
                & Domain("state", "in", ("done", "cancel"))
            ),
            "context": {"create": False},
        }

    def _l10n_pt_fiscal_documents(
        self, *, state=None, remote_id=None, order=None, limit=None
    ):
        """Find this source's registry rows without using the display cache."""
        registry = self.env["l10n_pt.fiscal.document"]
        if not self.ids:
            return registry.browse()
        domain = registry._source_domain(self)
        if state:
            domain &= Domain("state", "=", state)
        if remote_id:
            domain &= Domain("doc_remote_id", "=", remote_id)
        return registry.search(domain, order=order, limit=limit)

    def _l10n_pt_latest_fiscal_document(self):
        """Most recently issued done fiscal document for this record."""
        self.ensure_one()
        return self._l10n_pt_fiscal_documents(state="done", order="id desc", limit=1)

    def _l10n_pt_registry_provider(self, remote_id=None, *, fallback=False):
        """Provider that issued this record's legal documents.

        Live provider resolution follows the fiscal journal
        configuration, which a payment loses when its cancel
        unreconciles the settled invoices first; the registry rows
        keep the provider code that actually issued each document and
        remain the source of truth for voiding and PDF retrieval.
        ``remote_id`` scopes the lookup to one document; any lifecycle
        state counts — an already-annulled row still proves which
        provider issued the document.
        With ``fallback``, use current configuration only if there are no rows.
        """
        self.ensure_one()
        Provider = self.env["l10n_pt.fiscal.provider"]
        documents = self._l10n_pt_fiscal_documents(
            remote_id=str(remote_id) if remote_id else None,
        )
        company = self.company_id
        for code in dict.fromkeys(documents.mapped("provider")):
            provider = Provider._get_provider(code, company=company)
            if provider and provider.code in provider._provider_codes():
                return provider
        return self._l10n_pt_provider() if fallback and not documents else None

    def _l10n_pt_registry_code(self, remote_id=None):
        """Provider code recorded on this record's registry rows.

        Unlike ``_l10n_pt_registry_provider`` this does not check
        whether the adapter is still installed — used for error
        messages that must name the issuer even when it is gone.
        """
        self.ensure_one()
        document = self._l10n_pt_fiscal_documents(
            remote_id=str(remote_id) if remote_id else None,
        )[:1]
        return document.provider or False

    def _l10n_pt_report_pdf_attachment(self):
        """Certified PDF to serve instead of a QWeb render, if stored.

        Returns ``None`` when no certified PDF is available; the
        record's reports then render with ``l10n_pt_pdf_uncertified``
        set so templates can mark the copy as uncertified.
        """
        self.ensure_one()
        document = self._l10n_pt_latest_fiscal_document()
        if document and document.pdf_attachment_id:
            return document.pdf_attachment_id
        return None

    @api.depends()
    def _compute_l10n_pt_pdf_uncertified(self):
        for doc in self:
            document = doc._l10n_pt_latest_fiscal_document()
            doc.l10n_pt_pdf_uncertified = bool(
                document and not document.pdf_attachment_id
            )

    def _l10n_pt_doc_series_for(self, doc_type):
        """Local series configured for ``doc_type``, if any.

        A series picked on the document wins over the configuration pin; a
        stale pick from another provider never applies. Returns an
        empty recordset when nothing is configured so providers can
        fall back to their own resolution.
        """
        self.ensure_one()
        series = self.l10n_pt_doc_series_id
        if series and series.provider_id != self.l10n_pt_doc_provider_id:
            series = self.env["l10n_pt.fiscal.series"]
        if series:
            return series
        source = self._l10n_pt_fiscal_series_source()
        if source:
            return source._l10n_pt_doc_series(doc_type)
        return self.env["l10n_pt.fiscal.series"]

    def _l10n_pt_fiscal_series_source(self):
        """Return the configuration record holding this source's series pin."""
        return False
