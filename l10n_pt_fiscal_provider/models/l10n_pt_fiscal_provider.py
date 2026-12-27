# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import re
import time
from urllib.parse import parse_qsl, urlsplit

import requests

from odoo import api, exceptions, fields, models

from ..exceptions import L10nPtPdfPendingError

_PDF_RETRY_ATTEMPTS = 4
_PDF_RETRY_DELAY = 2
_PDF_DOWNLOAD_TIMEOUT = 15
_AT_DOC_CLASS_BY_KIND = {
    "invoice": "SI",
    "receipt": "PY",
    "transport": "MG",
    "commercial": "WD",
}


class L10nPtFiscalProvider(models.Model):
    """Shared adapter hooks for fiscal providers."""

    _inherit = "l10n_pt.fiscal.provider"

    mode = fields.Selection(
        [("production", "Production"), ("test", "Test")],
        string="Environment",
        default="production",
        required=True,
        help="In Test mode, the adapter must use test credentials or refuse requests.",
    )

    @api.model
    def _provider_codes(self):
        """Return the codes declared by the installed provider adapters."""
        return self._fields["code"].get_values(self.env)

    @api.model
    def _register_provider(self, code):
        """Get-or-create the durable registry row for an installed adapter.

        Called from each adapter's ``post_init_hook`` so the provider is
        selectable as soon as the module is installed. An existing row —
        e.g. archived by an administrator or left over from a previous
        install — is revived rather than duplicated; the row must persist
        across uninstall because issued documents reference it.
        """
        if code not in self._provider_codes():
            raise exceptions.UserError(
                self.env._(
                    "The legal document provider %(code)s is not installed.",
                    code=code,
                )
            )
        if record := self._get_provider(code):
            record.active = True
            return record
        label = dict(self._fields["code"].selection).get(code, code)
        return (
            self.sudo()
            .with_context(active_test=False)
            .create({"code": code, "name": label})
        )

    @api.model
    def _get_provider(self, code, company=None):
        """Return the registry row for ``code``, archived rows included.

        ``company`` scopes the lookup for adapters with per-company
        account rows: the base registry is a singleton per code and
        ignores it, but adapters whose rows are account instances —
        InvoiceXpress links one row per company — override this to
        resolve the row actually serving that company instead of an
        arbitrary one.
        """
        return (
            self.sudo()
            .with_context(active_test=False)
            .search([("code", "=", code)], limit=1)
        )

    # -- Provider hooks -----------------------------------------------------
    # Adapters override these hooks on records whose ``code`` they own.
    # Every override must start with ``if self.code != "<code>": return
    # super().<hook>(...)`` so records of other providers keep the
    # defaults below.
    #
    # ``document`` is the Odoo source record the legal document is issued
    # for — ``account.move`` for invoices and credit notes,
    # ``account.payment`` for receipts, and whatever source model future
    # bridges add. Adapters read it to build the provider payload and
    # store the issued identity through the document's
    # ``_l10n_pt_store_document``.
    def _is_available(self, configuration):
        """Return whether the provider can use the source's configuration."""
        return False

    def _get_document_type(self, document):
        """Return the document type code to use for this document.

        Codes must be AT document type codes (``FT``, ``NC``, ...),
        the same vocabulary as ``l10n_pt.fiscal.series.doc_type``:
        the document series picker matches the stored document type
        against that selection, so other vocabularies only get global
        (untyped) series.
        """
        return False

    def _create_fiscal_document(self, document):
        """Create and finalize the legal document on the provider.

        Implementations must be idempotent: posting a batch issues documents
        one by one inside a single transaction, so a failure on a later
        document rolls back the local writes of earlier ones while their
        remote documents stay issued. A repost must return the existing
        remote document (e.g. via an idempotency key) instead of creating a
        duplicate.

        Implementations write ``l10n_pt_doc_id`` and ``l10n_pt_doc_number``
        on the document through ``_l10n_pt_store_document``; the provider
        document link goes to ``preview_url`` on the fiscal document
        registry row at registration.
        """
        raise exceptions.UserError(
            self.env._(
                "The %(provider)s provider does not support issuing legal documents.",
                provider=self.name,
            )
        )

    def _check_issued_document_values(self, source, vals):
        """Check the provider result before registering a new issuance."""
        if not vals.get("doc_remote_id"):
            raise exceptions.UserError(
                self.env._("The provider did not return a remote document ID.")
            )
        if not str(vals.get("name") or "").strip():
            raise exceptions.UserError(
                self.env._("The provider did not return a document number.")
            )
        doc_type = vals["doc_type"]
        families = self.env["l10n_pt.fiscal.series.family"]
        doc_class = families._l10n_pt_doc_class_for_type(doc_type)
        document_kind = vals["document_kind"]
        expected_class = _AT_DOC_CLASS_BY_KIND.get(document_kind)
        if doc_class and expected_class and doc_class != expected_class:
            raise exceptions.UserError(
                self.env._(
                    "The provider returned %(type)s, which does not belong "
                    "to the %(kind)s document class.",
                    type=doc_type,
                    kind=document_kind,
                )
            )
        if vals["company_id"] != source.company_id.id:
            raise exceptions.UserError(
                self.env._("The provider returned a document for a different company.")
            )

    def _cancel_fiscal_document(self, document):
        """Void every issued legal document of the source ("anular").

        Template — the framework iterates the source's ``done`` registry
        rows and annuls each remote document through
        ``_cancel_fiscal_document_row``; adapters implement only that
        per-row remote void, which must be idempotent: a batch cancel
        calls this once per document and a retry after a mid-batch
        provider failure must not fail on documents already voided.

        Only the source's own rows are iterated — extended refs such as
        a move's reconciled payments are handled by their own flows.
        A source whose remote document exists but has no rows (the
        registry write can fail after issuance) goes through
        ``_annul_unregistered_document``.

        The user-provided annulment reason, when collected by the cancel
        wizard, is available in the context as
        ``l10n_pt_doc_cancel_reason``.
        """
        self.ensure_one()
        document.ensure_one()
        document.check_access("write")
        rows = document.with_env(self.env)._l10n_pt_fiscal_documents(state="done")
        if not rows:
            return self._annul_unregistered_document(document)
        for row in rows.sorted("id"):
            # The caller can cancel the source, but the registry is read-only.
            self._cancel_fiscal_document_row(row.sudo())

    def _cancel_fiscal_document_record(self, document):
        """Mirror a remote annulment on the fiscal registry row."""
        document.check_access("write")
        # The caller can void the source; elevating writes the audit row.
        document.with_env(self.env)._l10n_pt_fiscal_documents(
            remote_id=str(document.l10n_pt_doc_id),
        ).sudo()._record_cancellation()

    def _l10n_pt_issuance_ordinal(self):
        """Issuance intent ordinal for the in-flight creation call.

        ``l10n_pt_create_document`` stamps ``l10n_pt_issuance_ordinal``
        in context so the adapter can build an idempotency key that
        replays a retried attempt instead of minting a duplicate remote
        document. Call paths bypassing the mixin default to 1.
        """
        return self.env.context.get("l10n_pt_issuance_ordinal") or 1

    def _l10n_pt_cancel_reason(self):
        """Annulment reason from the context, with a generic fallback.

        The cancel wizards and the fiscal document form collect the
        reason and pass it as ``l10n_pt_doc_cancel_reason``; providers
        require a non-empty message on the remote transition.
        """
        return (
            self.env.context.get("l10n_pt_doc_cancel_reason") or "Anulado no Odoo"
        ).strip()

    def _cancel_fiscal_document_row(self, fiscal_document):
        """Void a single fiscal registry row on the provider ("anular").

        Optional — finer-grained than ``_cancel_fiscal_document``, which
        voids every document of a source record. Sources issuing several
        documents (pickings with multiple transport documents, payments
        settling several invoices) implement this so each registry row
        can be annulled on its own. Implementations annul only
        ``fiscal_document``'s remote document and mirror the row to
        ``cancel``.
        """
        raise exceptions.UserError(
            self.env._(
                "The %(provider)s provider does not support cancelling "
                "individual legal documents.",
                provider=self.name,
            )
        )

    def _annul_unregistered_document(self, document):
        """Void a remote document whose registry rows are missing.

        Optional — the registry write can fail after the remote
        document was issued, so a source can point at a live remote
        document with no ``done`` rows. Providers that can void it from
        the source's ``l10n_pt_doc_id`` implement this; the default
        refuses, because silently succeeding would orphan the remote
        document.
        """
        raise exceptions.UserError(
            self.env._(
                "The %(provider)s provider does not support cancelling "
                "legal documents.",
                provider=self.name,
            )
        )

    def _get_fiscal_document_pdf(self, document, remote_id=None):
        """Return the legal document's PDF bytes, or None if unavailable.

        Optional — providers without a PDF endpoint leave it out;
        no reference document is then stored on the record.
        ``remote_id`` overrides the document pointer: sources carrying
        several legal documents (multi-receipt payments) fetch each one
        by its own provider identifier.
        """
        return

    def _get_draft_document_pdf(self, document):
        """Return PDF bytes previewing the draft document, or None.

        Optional — providers with server-side draft support override
        this to create/update the remote draft and render its preview.
        Bytes are served as the print result; None falls back to the
        native draft render, and UserErrors (e.g. the preview is still
        generating) propagate so the user retries instead of getting
        the wrong render.
        """
        return

    def _l10n_pt_retry_pdf_operation(self, operation, *, raise_pending):
        """Run ``operation`` through the shared pending-render retry budget.

        Only the standard pending signal is retried. Permanent provider
        errors propagate immediately, preserving the caller's own error
        handling and avoiding four pointless attempts for configuration or
        validation failures.
        """
        delay = self.env.context.get("l10n_pt_pdf_retry_delay", _PDF_RETRY_DELAY)
        for attempt in range(_PDF_RETRY_ATTEMPTS):
            try:
                return operation()
            except L10nPtPdfPendingError:
                if attempt == _PDF_RETRY_ATTEMPTS - 1:
                    if raise_pending:
                        raise
                    return None
                time.sleep(delay)
        return None

    def _l10n_pt_download_pdf_url(self, pdf_url):
        """Download a provider-signed PDF URL, or return None when unsafe.

        The URL is requested exactly as supplied after validation: no API
        credentials are added and redirects are never followed. Only a
        successful response already carrying PDF bytes is returned.
        """
        safe_url = self._l10n_pt_validate_pdf_url(pdf_url)
        if not safe_url:
            return
        try:
            response = requests.get(
                safe_url, timeout=_PDF_DOWNLOAD_TIMEOUT, allow_redirects=False
            )
        except requests.RequestException:
            return
        if (
            response.status_code == 200
            and isinstance(response.content, bytes)
            and response.content.startswith(b"%PDF-")
        ):
            return response.content

    def _l10n_pt_validate_pdf_url(self, pdf_url):
        """Return a syntactically safe and trusted URL, otherwise False."""
        if not isinstance(pdf_url, str) or re.search(r"[\s\x00-\x1f\x7f\\]", pdf_url):
            return False
        try:
            url = urlsplit(pdf_url)
            host = url.hostname or ""
            port = url.port
        except ValueError:
            return False
        if (
            url.scheme != "https"
            or url.username is not None
            or url.password is not None
            or port not in (None, 443)
            or not re.fullmatch(r"[a-z0-9.-]+", host)
        ):
            return False
        if any(
            key.lower() == "api_key"
            for key, _value in parse_qsl(url.query, keep_blank_values=True)
        ):
            return False
        if not self._l10n_pt_is_trusted_pdf_host(host):
            return False
        return pdf_url

    def _l10n_pt_is_trusted_pdf_host(self, hostname):
        """Whether the provider may host signed PDFs on ``hostname``.

        Secure default: provider adapters opt in to their own download
        endpoints. ``hostname`` is the normalized lower-case host name.
        """
        return False

    def _fetch_pdf_on_cancel(self, document):
        """Return True to re-download the annulled document's PDF right
        after cancelling; False defers retrieval to the Print action.
        Providers that regenerate the annulled PDF asynchronously only
        fail the immediate attempt, so they opt out."""
        return True

    def _check_document_before_issue(self, document):
        """Validate ``document`` while it is still a draft, before posting.

        Called from ``account.move._post`` for provider-enabled documents
        that are due, so configuration and payload problems surface before
        the remote call inside ``_create_fiscal_document``. The check runs
        again at issuance; both paths must enforce the same rules. Default
        no-op — providers override with the usual ``self.code`` guard.
        """

    def _supports_document_series(self, document):
        """Return True when the provider can issue ``document`` on a
        user-chosen fiscal series.

        Default False: providers without per-document series
        selection keep their own defaults and the picker stays hidden.
        Called from a computed field on every form load:
        implementations must be cheap and must not call provider APIs.
        """
        return False

    def _requires_document_series(self, document):
        """Return True when issuing ``document`` without a chosen
        series is an error.

        Series *support* and series *requirement* are separate
        concerns: providers whose account already applies a default
        series (e.g. InvoiceXpress) override this to False — an empty
        pick then means the provider default, while a chosen series is
        still honored and validated. The default preserves the
        mandatory behavior for providers already relying on it.
        Implementations must be cheap and must not call provider APIs.
        """
        return self._supports_document_series(document)

    def _sync_document_series(self):
        """Mirror the provider's fiscal series into
        ``l10n_pt.fiscal.series`` for the current company.

        Optional: providers without a series API keep the default
        no-op. Implementations upsert records keyed on
        ``(provider record, company, remote_code)`` and return the
        number of records written for user feedback.
        """
        return 0

    def action_set_test_mode(self):
        self.ensure_one()
        self.mode = "test"

    def action_set_production_mode(self):
        self.ensure_one()
        self.mode = "production"

    def action_l10n_pt_sync_series(self):
        """Sync this provider's series from the provider form.

        Public RPC entry point (form header button): gate to internal
        users — the sync writes with sudo() and calls provider APIs.
        Providers without a series API answer the default no-op, and
        the notification says nothing was synchronized rather than
        pretending success.
        """
        self.ensure_one()
        if not self.env.user.has_group("base.group_user"):
            raise exceptions.AccessError(
                self.env._("Only internal users can synchronize document series.")
            )
        written = self._sync_document_series()
        if written:
            message = self.env._("%(count)s series synchronized.", count=written)
            message_type = "success"
        else:
            message = self.env._(
                "No series synchronized — the provider may not expose a series API."
            )
            message_type = "warning"
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Document series"),
                "message": message,
                "type": message_type,
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }
