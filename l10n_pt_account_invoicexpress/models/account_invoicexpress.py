# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
# Reference: https://github.com/bitmario/invoicexpress-api-python

import json
import logging
import pprint
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import sleep

import requests
from werkzeug.urls import url_join

from odoo import api, exceptions, fields, models

from odoo.addons.l10n_pt_account_fiscal_provider.exceptions import (
    L10nPtPdfPendingError,
)

_logger = logging.getLogger(__name__)

# AT document type -> InvoiceXpress endpoint/document vocabulary.
INVOICEXPRESS_DOC_TYPES = {
    "FT": "invoice",
    "FR": "invoice_receipt",
    "FS": "simplified_invoice",
    "NC": "credit_note",
    "ND": "debit_note",
}
# Journal document type selection -> AT code.
JOURNAL_DOC_TYPES = {
    "invoice": "FT",
    "invoice_receipt": "FR",
    "simplified_invoice": "FS",
}
DOC_TYPE_PREFIXES = {
    "FT": "FT",
    "FR": "FR",
    "FS": "FS",
    "NC": "NC",
    "ND": "ND",
}
# AT document type -> sequence category in the provider's série
# collections. Each category carries its own sequence id, validation
# code and numbering inside the collection.
SEQUENCE_CATEGORIES = {
    "FT": "invoice",
    "FR": "invoice_receipt",
    "FS": "simplified_invoice",
    "NC": "credit_note",
    "ND": "debit_note",
    "RG": "receipt",
    "GT": "transport",
    "GR": "shipping",
    "GD": "devolution",
}
# InvoiceXpress signed PDFs are served from its own domain or Amazon S3
# endpoint hosts, independently of the bucket or service name.
INVOICEXPRESS_S3_HOST = re.compile(
    r"(?:[a-z0-9][a-z0-9.-]*\.)?"
    r"s3(?:[.-](?:dualstack\.)?[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+)?"
    r"\.amazonaws\.com"
)


def _archive_invoicexpress_providers(records):
    # Provider rows are kept for history; uninstalling the adapter
    # archives them so journals stop offering a dead provider.
    records.sudo().write({"active": False})


# pylint: disable=consider-merging-classes-inherited
class L10nPtFiscalProviderInvoiceXpress(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    code = fields.Selection(
        selection_add=[("invoicexpress", "InvoiceXpress")],
        ondelete={"invoicexpress": _archive_invoicexpress_providers},
    )
    # The provider record is the InvoiceXpress account instance: it
    # carries the account credentials and behavior options. Companies
    # link to the row serving them through
    # ``res.company.invoicexpress_provider_id``.
    invoicexpress_account_name = fields.Char(
        string="InvoiceXpress Account Name",
        copy=False,
    )
    invoicexpress_api_key = fields.Char(
        string="InvoiceXpress API Key",
        groups="account.group_account_manager",
        copy=False,
    )
    invoicexpress_test_account_name = fields.Char(copy=False)
    invoicexpress_test_api_key = fields.Char(
        groups="account.group_account_manager",
        copy=False,
    )
    invoicexpress_sync_contact_details = fields.Boolean(
        string="Sync InvoiceXpress Contact Details",
        default=True,
        help="Send the customer email and phone number when syncing contacts "
        "to InvoiceXpress.",
    )

    # -- Configuration ------------------------------------------------------

    @api.model
    def _get_provider(self, code, company=None):
        """The InvoiceXpress account serving a company.

        InvoiceXpress rows are per-company account instances: the
        account is the provider record linked to the company — the one
        passed, or the environment company for document-less calls —
        and journals, operation types and sale orders of the same
        company all share it. Every credential or option check must
        resolve through here so validation and issuance never disagree
        on the account. A company without a linked provider resolves
        to nothing: there is no guessing which account might serve it,
        and callers fail or report unavailability instead.
        """
        if code != "invoicexpress":
            return super()._get_provider(code, company=company)
        company = company or self.env.company
        return company.sudo().invoicexpress_provider_id

    def _provider_config(self, provider):
        """Validated credentials for calls against an InvoiceXpress account.

        Document-less calls (the series sync) resolve the provider record
        directly; document calls reach the same provider through the
        journal's company in ``_get_config``.
        """
        if provider.mode == "test":
            account_name = provider.invoicexpress_test_account_name
            api_key = provider.invoicexpress_test_api_key
            if not account_name or not api_key:
                raise exceptions.UserError(
                    self.env._("Set the InvoiceXpress test account name and API key.")
                )
            production_account = provider.invoicexpress_account_name or ""
            if account_name.lower() == production_account.lower():
                raise exceptions.UserError(
                    self.env._("Use a different InvoiceXpress account for Test mode.")
                )
        else:
            account_name = provider.invoicexpress_account_name
            api_key = provider.invoicexpress_api_key
        if not account_name or not api_key:
            raise exceptions.UserError(
                self.env._(
                    "Set the InvoiceXpress account name and API key "
                    "on the InvoiceXpress provider record."
                )
            )
        if not re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", account_name
        ):
            raise exceptions.UserError(
                self.env._(
                    "Enter a valid InvoiceXpress account name "
                    "on the InvoiceXpress provider record."
                )
            )
        return {"account_name": account_name, "api_key": api_key}

    def _has_invoicexpress_account(self):
        self.ensure_one()
        # Keep fiscal issuance enabled when switching modes. If the selected
        # credentials are missing, _provider_config must fail rather than skip issuance.
        return bool(
            (self.invoicexpress_account_name and self.invoicexpress_api_key)
            or (
                self.invoicexpress_test_account_name and self.invoicexpress_test_api_key
            )
        )

    def _get_config(self, journal):
        journal.check_access("read")
        provider = self._get_provider("invoicexpress", company=journal.company_id)
        return self._provider_config(provider)

    def _invoicexpress_historical_config(
        self, carrier, source, remote_id, *, fiscal_document=None, require_account=False
    ):
        """Credentials for a request on an already-issued document.

        The account that handled the issuance is evidence recorded on
        the registry row — or on the source pointer when the row is
        missing — and a known mismatch stops the call before any remote
        request. A document without account evidence keeps the legacy
        behavior by default: it runs on the currently configured
        account. Operations passing ``require_account`` refuse to use
        the configured account without evidence of the original issuer.
        """
        config = self._get_config(carrier)
        rows = fiscal_document
        if rows is None:
            rows = (
                source.with_env(self.env)
                ._l10n_pt_fiscal_documents(remote_id=str(remote_id))
                .filtered(
                    lambda row: (
                        row.provider == "invoicexpress"
                        and row.company_id == source.company_id
                    )
                )
            )
        accounts = set(rows.mapped("provider_account")) - {"-", False}
        if (
            not accounts
            and str(source.l10n_pt_doc_id or "") == str(remote_id)
            and source.invoicexpress_issued_account
        ):
            accounts.add(source.invoicexpress_issued_account)
        if require_account and not accounts:
            raise exceptions.UserError(
                self.env._(
                    "Verify the issuing InvoiceXpress account on the fiscal "
                    "document before proceeding."
                )
            )
        if accounts and accounts != {config["account_name"].lower()}:
            raise exceptions.UserError(
                self.env._(
                    "This document was issued on InvoiceXpress account "
                    "%(account)s. Configure the original account before "
                    "proceeding.",
                    account=", ".join(sorted(accounts)),
                )
            )
        return config

    def _invoicexpress_verification_target(self, source, fiscal_document):
        # Maps a registry row to the credentials carrier and remote
        # endpoint family the verification read must use; only explicit
        # AT document types map — guessed draft or VAT-MOSS endpoints
        # stay unverifiable.
        if (
            source._name == "account.move"
            and fiscal_document.document_kind == "invoice"
        ):
            return source.journal_id, INVOICEXPRESS_DOC_TYPES.get(
                fiscal_document.doc_type
            )
        if (
            source._name == "account.payment"
            and fiscal_document.document_kind == "receipt"
            and fiscal_document.doc_type == "RG"
        ):
            return source.journal_id, "receipt"
        return None, None

    def _build_url(self, config, path):
        base_url = "https://{}.app.invoicexpress.com/".format(config["account_name"])
        return url_join(base_url, path)

    def _build_headers(self, config, headers_add=None):
        headers = {"content-type": "application/json", "accept": "application/json"}
        if headers_add:
            headers.update(headers_add)
        return headers

    def _build_params(self, config, params_add):
        params = {"api_key": config["api_key"]}
        if params_add:
            params.update(params_add)
        return params

    def _check_http_status(self, response):
        if response.status_code not in [200, 201]:
            errors = []
            json_data = None
            try:
                if response.content:
                    json_data = response.json()
                    if isinstance(json_data, dict):
                        errors = json_data.get("errors", [])
                    elif isinstance(json_data, list):
                        # Some endpoints answer failures with a bare
                        # array of error objects instead of the usual
                        # {"errors": [...]} envelope.
                        errors = json_data
            except ValueError:
                # Response doesn't contain JSON, use text content or empty errors
                if response.text:
                    errors = [response.text]

            if isinstance(errors, list) and len(errors) > 0:
                msg = "\n".join(
                    "- " + (x.get("error") if isinstance(x, dict) else str(x))
                    for x in errors
                )
            elif isinstance(errors, dict):
                msg = errors.get("error", False) or repr(errors)
            elif json_data:
                # If we have JSON but no errors field, show the whole response
                msg = repr(json_data)
            else:
                # Handle empty responses or provide a more descriptive message
                msg = response.text or ""

            raise exceptions.ValidationError(
                self.env._(
                    "Error running API request (%(status_code)s %(reason)s):\n%(json)s",
                    status_code=response.status_code,
                    reason=response.reason,
                    json=msg,
                )
            )

    def _call(
        self,
        journal,
        endpoint,
        verb="GET",
        headers=None,
        params=None,
        payload=None,
        raise_errors=True,
    ):
        return self._call_config(
            journal if isinstance(journal, dict) else self._get_config(journal),
            endpoint,
            verb=verb,
            headers=headers,
            params=params,
            payload=payload,
            raise_errors=raise_errors,
        )

    def _call_provider(
        self,
        provider,
        endpoint,
        verb="GET",
        headers=None,
        params=None,
        payload=None,
        raise_errors=True,
    ):
        """API call against a provider account directly, without a journal.

        Account-wide concerns — the series sync — have no journal to
        resolve credentials through; the provider record is the account.
        """
        return self._call_config(
            self._provider_config(provider),
            endpoint,
            verb=verb,
            headers=headers,
            params=params,
            payload=payload,
            raise_errors=raise_errors,
        )

    def _call_config(
        self,
        config,
        endpoint,
        verb="GET",
        headers=None,
        params=None,
        payload=None,
        raise_errors=True,
    ):
        request_url = self._build_url(config, endpoint)
        request_headers = self._build_headers(config, headers)
        request_params = self._build_params(config, params)
        request_data = payload and json.dumps(payload) or ""
        _logger.debug(
            "\nRequest for %s %s:\n%s",
            request_url,
            verb,
            pprint.pformat(payload, indent=1),
        )
        try:
            response = self._request_with_rate_limit_retry(
                verb,
                request_url,
                params=request_params,
                data=request_data,
                headers=request_headers,
                timeout=15,
            )
        except requests.RequestException as error:
            # Transport failures (timeout, DNS, connection reset) carry
            # no HTTP status, so raise_errors cannot apply: they always
            # surface as a retryable user error instead of escaping as
            # a raw 500. A repost is safe — the deterministic
            # proprietary_uid keeps a retried issuance from minting a
            # duplicate remote document.
            raise exceptions.UserError(
                self.env._(
                    "Could not connect to InvoiceXpress: %(error)s\n"
                    "Check the connection and try again.",
                    error=error,
                )
            ) from error
        try:
            response_data = (
                pprint.pformat(response.json(), indent=1)
                if response.text.startswith("{")
                else response.text
            )
        except ValueError:
            response_data = response.text
        _logger.debug("\nResponse %s: %s", response.status_code, response_data)
        if raise_errors:
            self._check_http_status(response)
        return response

    def _request_with_rate_limit_retry(self, verb, url, **kwargs):
        waits = (2, 4) if verb.upper() in ("GET", "HEAD") else ()
        budget = 15
        response = requests.request(verb, url, **kwargs)
        for fallback in waits:
            if response.status_code != 429:
                break
            retry_after = response.headers.get("Retry-After")
            delay = self._rate_limit_delay(retry_after, fallback)
            if delay > budget:
                break
            response.close()
            sleep(delay)
            budget -= delay
            response = requests.request(verb, url, **kwargs)
        return response

    @staticmethod
    def _rate_limit_delay(retry_after, fallback):
        if not isinstance(retry_after, str):
            return fallback
        retry_after = retry_after.strip()
        try:
            if retry_after.isascii() and retry_after.isdecimal():
                return int(retry_after)
            date = parsedate_to_datetime(retry_after)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            return max(0, (date - datetime.now(UTC)).total_seconds())
        except (ValueError, OverflowError):
            return fallback

    # -- l10n_pt.fiscal.provider contract ------------------------------------

    def _sync_document_series(self):
        """Mirror the AT-registered sequences of each InvoiceXpress collection."""
        if self.code != "invoicexpress":
            return super()._sync_document_series()
        self.ensure_one()
        company = (
            self.env["res.company"].search(
                [("invoicexpress_provider_id", "=", self.id)], limit=1
            )
            or self.env.company
        )
        response = self._call_provider(self, "sequences.json")
        sequences = response.json().get("sequences") or []
        Family = self.env["l10n_pt.fiscal.series.family"].sudo()
        snapshot = {}
        for sequence in sequences:
            serie = sequence["serie"]
            family = Family.browse()
            for doc_type, category in SEQUENCE_CATEGORIES.items():
                sequence_id = sequence.get(f"current_{category}_sequence_id")
                validation_code = (
                    sequence.get(f"current_{category}_validation_code") or ""
                )
                if not sequence_id or validation_code in ("", "N/D", "N/A"):
                    continue
                if not family:
                    # The collection groups its typed series into one
                    # family: created lazily on the first eligible
                    # category and reused by the rest. A family is never
                    # removed because a category disappears — mirrors
                    # only deactivate.
                    family = Family.search(
                        [
                            ("provider_id", "=", self.id),
                            ("company_id", "=", company.id),
                            ("remote_code", "=", str(sequence["id"])),
                        ],
                        limit=1,
                    )
                    if family:
                        if family.name != serie:
                            family.name = serie
                    else:
                        family = Family.create(
                            {
                                "provider_id": self.id,
                                "company_id": company.id,
                                "remote_code": str(sequence["id"]),
                                "name": serie,
                            }
                        )
                snapshot[f"{sequence['id']}:{doc_type}"] = {
                    "name": f"{serie} ({doc_type})",
                    "code": serie,
                    "doc_type": doc_type,
                    "family_id": family.id,
                    "metadata": {
                        "collection_id": sequence["id"],
                        "category": category,
                        "sequence_id": sequence_id,
                        "validation_code": validation_code,
                        "default_sequence": bool(sequence.get("default_sequence")),
                        "raw": sequence,
                    },
                }
        return self.env["l10n_pt.fiscal.series"]._apply_series_snapshot(
            self, company, snapshot
        )

    def _is_available(self, journal):
        if self.code != "invoicexpress":
            return super()._is_available(journal)
        if journal._name != "account.journal" or journal.country_code != "PT":
            return False
        provider = self._get_provider("invoicexpress", company=journal.company_id)
        if not provider or not provider._has_invoicexpress_account():
            return False
        # Sale journals need the document type pick; bank journals only
        # issue payment receipts, which carry no such configuration.
        if journal.type == "bank":
            return True
        return bool(JOURNAL_DOC_TYPES.get(journal.invoicexpress_doc_type))

    def _auto_create_payment_receipts(self, journal):
        if self.code != "invoicexpress":
            return super()._auto_create_payment_receipts(journal)
        # Automatic RG issuance is the automatic receipt policy.
        provider = self._get_provider("invoicexpress", company=journal.company_id)
        return provider.receipt_policy == "automatic"

    def _get_document_type(self, document):
        if self.code != "invoicexpress":
            return super()._get_document_type(document)
        if document._name == "account.payment":
            # Receipts (RG) liquidate money received; outbound payments
            # carry no fiscal document.
            return "RG" if document.payment_type == "inbound" else False
        if document._name != "account.move":
            return False
        if document.move_type == "out_refund":
            return "NC"
        if document.move_type == "out_invoice" and document.debit_origin_id:
            return "ND"
        # A journal series family decouples the document type from any
        # series pick: the configured invoice type decides.
        if document.journal_id.l10n_pt_doc_series_family_id:
            return (
                JOURNAL_DOC_TYPES.get(document.journal_id.invoicexpress_doc_type)
                or False
            )
        # A typed series pick decides the document type: an FR series
        # turns the invoice into an invoice-receipt even when the
        # journal's InvoiceXpress default is plain invoice. Only
        # invoice-family types override — rectificativos keep their
        # move-type derivation above.
        series = document.l10n_pt_doc_series_id
        if (
            series
            and series.provider_id == document.l10n_pt_doc_provider_id
            and series.doc_type in ("FT", "FR")
        ):
            return series.doc_type
        return (
            JOURNAL_DOC_TYPES.get(document.journal_id.invoicexpress_doc_type) or False
        )

    def _supports_document_series(self, document):
        if self.code != "invoicexpress":
            return super()._supports_document_series(document)
        return document._name == "account.move" and document.is_sale_document()

    def _requires_document_series(self, document):
        if self.code != "invoicexpress":
            return super()._requires_document_series(document)
        # The InvoiceXpress account applies its own default series when
        # none is chosen — a pick is an explicit override, never a
        # precondition for issuance.
        return False

    def _invoicexpress_collection_series(self, company, collection_id, name, doc_type):
        """Active typed series mirror for one provider collection.

        ``collection_id`` is the InvoiceXpress collection identifier the
        family stores as ``remote_code``; the typed mirror's
        ``remote_code`` is ``<collection_id>:<doc_type>``. Provider,
        company and active filters make the match unique — a missing or
        inactive row blocks issuance rather than guessing a series.
        """
        self.ensure_one()
        Series = self.env["l10n_pt.fiscal.series"]
        series = Series.browse()
        if collection_id:
            series = Series.search(
                [
                    ("provider_id", "=", self.id),
                    ("company_id", "=", company.id),
                    ("remote_code", "=", f"{collection_id}:{doc_type}"),
                    ("doc_type", "=", doc_type),
                    ("active", "=", True),
                ],
                limit=1,
            )
        if not series:
            raise exceptions.UserError(
                self.env._(
                    "Series %(series)s has no active %(type)s sequence. "
                    "Sync the document series and check its registration "
                    "with the provider.",
                    series=name,
                    type=doc_type,
                )
            )
        return series

    def _resolve_document_sequence_id(self, document, *, config=None):
        """Live InvoiceXpress sequence id for the document's series.

        Returns None when no series is selected or pinned — the
        provider account default then applies. A selected series is
        revalidated against the live API: the mirrored sequence id can
        be stale (the remote sequence renews) and the category must
        still be AT-registered. Failures raise before any remote
        document is created — silently falling back to the account
        default would certify the wrong series.
        """
        self.ensure_one()
        series = document._l10n_pt_doc_series_for(document.l10n_pt_doc_type)
        if not series:
            return None
        remote = self._validate_series_live(
            config if config is not None else document._l10n_pt_fiscal_series_source(),
            series,
            document.l10n_pt_doc_type,
            document,
        )
        category = SEQUENCE_CATEGORIES[document.l10n_pt_doc_type]
        return remote.get(f"current_{category}_sequence_id")

    def _validate_series_live(self, config, series, doc_type, document):
        """Live remote collection row for a series, after validation.

        The series must belong to this provider and the document's
        company, match the document type exactly, and still be
        AT-registered for the category remotely. Every failure raises a
        user-facing error naming the series and the document — a stale
        or invalid series never silently falls back to the account
        default.
        """
        self.ensure_one()
        if series.provider_id != self or series.company_id != document.company_id:
            raise exceptions.UserError(
                self.env._(
                    "The series %(series)s on %(doc)s does not belong to this "
                    "company's InvoiceXpress provider.",
                    series=series.display_name,
                    doc=document.display_name,
                )
            )
        if not series.doc_type or series.doc_type != doc_type:
            raise exceptions.UserError(
                self.env._(
                    "The series %(series)s is registered for %(series_type)s "
                    "documents and cannot issue %(doc)s (%(type)s).",
                    series=series.display_name,
                    series_type=series.doc_type or "?",
                    doc=document.display_name,
                    type=doc_type,
                )
            )
        metadata = series.metadata or {}
        collection_id = metadata.get("collection_id")
        category = SEQUENCE_CATEGORIES.get(doc_type)
        if not collection_id or not category:
            raise exceptions.UserError(
                self.env._(
                    "The series %(series)s cannot be used for %(doc)s: it is "
                    "missing its InvoiceXpress collection data — run the "
                    "series synchronization.",
                    series=series.display_name,
                    doc=document.display_name,
                )
            )
        response = self._call(config, f"sequences/{collection_id}.json", "GET")
        remote = response.json().get("sequence") or {}
        validation_code = remote.get(f"current_{category}_validation_code") or ""
        if not remote.get(f"current_{category}_sequence_id") or validation_code in (
            "",
            "N/D",
            "N/A",
        ):
            raise exceptions.UserError(
                self.env._(
                    "The series %(series)s is no longer registered with the "
                    "Tax Authority for %(type)s documents and cannot issue "
                    "%(doc)s — choose another series or fix the registration "
                    "in InvoiceXpress.",
                    series=series.display_name,
                    type=doc_type,
                    doc=document.display_name,
                )
            )
        return remote

    def _check_document_before_issue(self, document):
        if self.code != "invoicexpress":
            return super()._check_document_before_issue(document)
        document.ensure_one()
        if document._name != "account.move":
            return
        if document.journal_id.l10n_pt_doc_provider_id != self:
            raise exceptions.UserError(
                self.env._(
                    "The journal %(journal)s is not assigned to the "
                    "InvoiceXpress provider.",
                    journal=document.journal_id.display_name,
                )
            )
        if not self._is_available(document.journal_id):
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress is not configured for journal %(journal)s: "
                    "set the account name, API key and document type.",
                    journal=document.journal_id.display_name,
                )
            )
        if document.journal_id.l10n_pt_doc_series_family_id:
            # Under a series family the journal's configured type
            # decides; refresh the stored type, which may predate the
            # family configuration.
            document._l10n_pt_sync_doc_type()
        document._validate_invoicexpress_nonnegative_lines()
        document._validate_invoicexpress_tax_exemption()
        if document.l10n_pt_doc_type == "ND":
            document._prepare_invoicexpress_debit_reference(document.debit_origin_id)
        self._check_invoicexpress_correction_account(document)

    def _check_invoicexpress_correction_account(self, document):
        if document.l10n_pt_doc_type == "NC":
            origin = document.reversed_entry_id
        elif document.l10n_pt_doc_type == "ND":
            origin = document.debit_origin_id
        else:
            return
        if (
            origin.l10n_pt_doc_provider_id.code != "invoicexpress"
            or not origin.l10n_pt_doc_id
        ):
            return
        if origin.company_id != document.company_id:
            raise exceptions.UserError(
                self.env._(
                    "The original document must have been issued by the "
                    "same InvoiceXpress account."
                )
            )
        self._invoicexpress_historical_config(
            document.journal_id, origin, origin.l10n_pt_doc_id, require_account=True
        )

    def _get_draft_document_pdf(self, document):
        if self.code != "invoicexpress":
            return super()._get_draft_document_pdf(document)
        document.ensure_one()
        if (
            document._name != "account.move"
            or document.state != "draft"
            or document.l10n_pt_doc_provider_id != self
            or document.l10n_pt_doc_id
        ):
            return None
        document.check_access("read")
        if document.journal_id.l10n_pt_doc_series_family_id:
            # Same refresh as issuance: the journal type may have
            # changed since the draft was created.
            document._l10n_pt_sync_doc_type()
        doctype = INVOICEXPRESS_DOC_TYPES.get(document.l10n_pt_doc_type)
        if not doctype:
            return None
        self._check_invoicexpress_correction_account(document)
        config = self._get_config(document.journal_id)
        remote_id = self._sync_remote_draft(document, doctype, config=config)
        # The draft PDF renders asynchronously, so the first preview
        # after a create or update almost always answers 202 — retry
        # briefly inside the print action instead of failing it.
        return self._l10n_pt_retry_pdf_operation(
            lambda: self._fetch_document_pdf(config, remote_id),
            raise_pending=True,
        )

    def _create_fiscal_document(self, document):
        if self.code != "invoicexpress":
            return super()._create_fiscal_document(document)
        document.ensure_one()
        document.check_access("write")
        if document._name == "account.payment":
            return self._create_receipt(document)
        if document._name != "account.move":
            return
        if document.l10n_pt_doc_provider_id != self:
            raise exceptions.UserError(
                self.env._(
                    "The document %(doc)s is not assigned to the "
                    "InvoiceXpress provider.",
                    doc=document.display_name,
                )
            )
        if document.state != "posted":
            raise exceptions.UserError(
                self.env._(
                    "Post the invoice before issuing the InvoiceXpress document."
                )
            )
        if document.l10n_pt_doc_id:
            return
        doc_type = document.l10n_pt_doc_type
        doctype = INVOICEXPRESS_DOC_TYPES.get(doc_type)
        if not doctype:
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress cannot issue %(type)s documents.",
                    type=doc_type or "?",
                )
            )
        # Freeze the account credentials for this issuance: every
        # document request below — draft refresh, creation, finalize —
        # must hit the same InvoiceXpress account.
        config = self._get_config(document.journal_id)
        # The typed series actually issued — the family-resolved mirror
        # for family journals, the document pick otherwise — is stored
        # on the move so rectificativos keep its family.
        series = document._l10n_pt_doc_series_for(doc_type)
        payload = document._prepare_invoicexpress_vals(config=config)
        # A previewed document already exists remotely as a draft: the
        # issuance finalizes it in place, refreshing the content first —
        # anything edited after the last preview must reach the certified
        # document. A draft deleted on the backend falls through to a
        # fresh creation. A draft mirrored under another account or
        # document type is foreign: it is neither updated nor finalized.
        draft_id = self._invoicexpress_matching_draft_id(document, doctype, config)
        permalink = None
        remote_id = None
        if draft_id:
            response = self._call(
                config,
                f"{doctype}s/{draft_id}.json",
                "PUT",
                payload=payload,
                raise_errors=False,
            )
            if response.status_code == 200:
                remote_id = draft_id
                values = response.json().get(doctype) or {}
                permalink = values.get("permalink")
            elif response.status_code != 404:
                raise exceptions.UserError(
                    self.env._(
                        "InvoiceXpress error %(code)s updating the draft: %(error)s",
                        code=response.status_code,
                        error=response.text,
                    )
                )
        if not remote_id:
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
        values1, permalink = self._finalize_invoicexpress_document(
            config, doctype, remote_id, permalink
        )
        seqnum = values1 and values1.get("inverted_sequence_number")
        if not seqnum:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response"
                    " is missing a sequence number."
                )
            )
        prefix = DOC_TYPE_PREFIXES.get(doc_type)
        doc_number = f"{prefix} {seqnum}" if prefix else seqnum
        document._invoicexpress_clear_draft()
        document._l10n_pt_store_document(
            remote_id,
            doc_number,
            extra={
                "invoicexpress_remote_doc_type": doctype,
                "invoicexpress_issued_account": config["account_name"].lower(),
                "l10n_pt_doc_series_id": series.id or False,
            },
        )
        document._l10n_pt_record_issued_invoice(
            self.code,
            config["account_name"].lower(),
            doc_type,
            remote_id,
            doc_number,
            preview_url=permalink,
            external_reference=payload.get("proprietary_uid"),
        )
        if document.payment_reference == document.name:
            document.payment_reference = doc_number

    def _finalize_invoicexpress_document(self, config, doctype, remote_id, permalink):
        """Finalize the remote document, returning its values and permalink.

        A first issuance attempt may have finalized the document remotely
        and then rolled back locally: the retried creation replays the
        same document through the proprietary uid, but finalizing it again
        is rejected. The desired end state is already reached remotely,
        so the document is recovered as-is — unless it is somehow still a
        draft, in which case the original rejection stands.
        """
        response = self._call(
            config,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={"invoice": {"state": "finalized"}},
            raise_errors=False,
        )
        if response.status_code == 200:
            return response.json().get(doctype), permalink
        if response.status_code == 422:
            values = (
                self._call(config, f"{doctype}s/{remote_id}.json", "GET")
                .json()
                .get(doctype)
            )
            if values and values.get("status") not in (None, "draft"):
                return values, permalink or values.get("permalink")
        raise exceptions.UserError(
            self.env._(
                "InvoiceXpress error %(code)s finalizing the document: %(error)s",
                code=response.status_code,
                error=response.text,
            )
        )

    # -- Recovery of diverged documents -----------------------------------

    def _recover_document(self, document, reference):
        """Adopt a remotely finalized invoice-type document lost locally.

        Exception-case failover: issuance succeeded in InvoiceXpress but
        the local registration is missing (a rollback, a crash, or the
        document was issued directly in the backoffice). The remote
        document is the fiscal truth once final, so it is adopted as-is
        after validating it really is this document's counterpart.
        """
        document.ensure_one()
        doc_type = document.l10n_pt_doc_type
        doctype = INVOICEXPRESS_DOC_TYPES.get(doc_type)
        if not doctype:
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress cannot recover %(type)s documents.",
                    type=doc_type or "?",
                )
            )
        config = self._get_config(document.journal_id)
        values = self._find_remote_document(config, doctype, reference)
        self._check_recoverable_document(document, values)
        seqnum = values.get("inverted_sequence_number")
        prefix = DOC_TYPE_PREFIXES.get(doc_type)
        doc_number = f"{prefix} {seqnum}" if prefix else seqnum
        document._invoicexpress_clear_draft()
        document._l10n_pt_store_document(
            values["id"],
            doc_number,
            extra={
                "invoicexpress_remote_doc_type": doctype,
                "invoicexpress_issued_account": config["account_name"].lower(),
            },
        )
        document._l10n_pt_record_issued_invoice(
            self.code,
            config["account_name"].lower(),
            doc_type,
            values["id"],
            doc_number,
            preview_url=values.get("permalink"),
        )
        document.message_post(
            body=self.env._(
                "InvoiceXpress document %(number)s recovered and adopted "
                "from the provider account.",
                number=doc_number,
            )
        )
        return doc_number

    def _recover_receipt(self, payment, reference):
        """Adopt a remotely finalized receipt liquidating this payment.

        Same failover shape as ``_recover_document`` for the receipt
        flow: the remote receipt stands but the payment carries no
        local link, and reissuing is rejected by the already settled
        invoice. The receipt amount must match one of the payment's
        invoice allocations — a mismatch means the remote receipt is
        the wrong fiscal document and must be corrected there instead.
        """
        payment.ensure_one()
        journal = payment._l10n_pt_fiscal_journal()
        config = self._get_config(journal)
        values = self._find_remote_document(config, "receipt", reference)
        status = values.get("status")
        if status in (None, "draft", "canceled", "annulled"):
            raise exceptions.UserError(
                self.env._(
                    "The remote receipt is not finalized (status: %(status)s) "
                    "and cannot be recovered.",
                    status=status or "unknown",
                )
            )
        total = float(values.get("total") or 0.0)
        allocations = set(payment._l10n_pt_receipt_lines().values())
        allocations.add(payment.amount)
        rounding = payment.currency_id.rounding or 0.01
        if not any(abs(total - amount) < rounding for amount in allocations):
            raise exceptions.UserError(
                self.env._(
                    "The remote receipt total %(total)s matches neither the "
                    "payment amount nor any of its invoice allocations "
                    "(%(amounts)s). The receipt cannot be adopted: correct "
                    "it in InvoiceXpress instead.",
                    total=total,
                    amounts=", ".join(str(amount) for amount in sorted(allocations)),
                )
            )
        seqnum = values.get("inverted_sequence_number")
        doc_number = f"RG {seqnum}" if seqnum else False
        payment._l10n_pt_store_document(
            values["id"],
            doc_number,
            extra={"invoicexpress_issued_account": config["account_name"].lower()},
        )
        payment._l10n_pt_record_issued_receipt(
            self.code,
            config["account_name"].lower(),
            "RG",
            values["id"],
            doc_number,
            amount=total,
            preview_url=values.get("permalink"),
        )
        payment.message_post(
            body=self.env._(
                "InvoiceXpress receipt %(number)s recovered and adopted "
                "from the provider account.",
                number=doc_number,
            )
        )
        return doc_number

    def _check_recoverable_document(self, document, values):
        """Refuse to adopt a remote document that is not the counterpart
        of the Odoo document: wrong lifecycle state, total or client."""
        status = values.get("status")
        if status in (None, "draft", "canceled", "annulled"):
            raise exceptions.UserError(
                self.env._(
                    "The remote document is not finalized (status: %(status)s) "
                    "and cannot be recovered.",
                    status=status or "unknown",
                )
            )
        total = float(values.get("total") or 0.0)
        rounding = document.currency_id.rounding or 0.01
        if abs(total - document.amount_total) >= rounding:
            raise exceptions.UserError(
                self.env._(
                    "The remote document total %(total)s does not match the "
                    "Odoo document total %(amount)s. Refusing to adopt it.",
                    total=total,
                    amount=document.amount_total,
                )
            )
        remote_vat = "".join(
            char
            for char in str((values.get("client") or {}).get("fiscal_id") or "")
            if char.isdigit()
        )
        local_vat = "".join(
            char for char in str(document.partner_id.vat or "") if char.isdigit()
        )
        if remote_vat and local_vat and remote_vat != local_vat:
            raise exceptions.UserError(
                self.env._(
                    "The remote document client VAT %(remote)s does not match "
                    "the Odoo customer VAT %(local)s. Refusing to adopt it.",
                    remote=remote_vat,
                    local=local_vat,
                )
            )

    def _find_remote_document(self, config, doctype, reference):
        """Locate a remote document by backoffice id/URL or sequence number.

        Bare digits and backoffice URLs carry the numeric id directly;
        anything else is treated as a sequence number (the document type
        prefix, e.g. ``FT `` or ``RG ``, is stripped) and searched in the
        corresponding endpoint family.
        """
        remote_id, sequence = self._parse_document_reference(reference)
        if remote_id:
            response = self._call(
                config, f"{doctype}s/{remote_id}.json", "GET", raise_errors=False
            )
            values = response.status_code == 200 and response.json().get(doctype)
        else:
            response = self._call(
                config, f"{doctype}s.json", "GET", params={"text": sequence}
            )
            candidates = [
                values
                for values in response.json().get(f"{doctype}s", [])
                if values.get("inverted_sequence_number") == sequence
            ]
            values = None
            if len(candidates) == 1:
                detail = self._call(
                    config,
                    f"{doctype}s/{candidates[0]['id']}.json",
                    "GET",
                    raise_errors=False,
                )
                if detail.status_code == 200:
                    values = detail.json().get(doctype)
        if not values:
            raise exceptions.UserError(
                self.env._(
                    "No finalized InvoiceXpress document found for "
                    "'%(reference)s'. Check the document number in the "
                    "InvoiceXpress backoffice.",
                    reference=reference,
                )
            )
        return values

    @staticmethod
    def _parse_document_reference(reference):
        """Split a user-provided reference into (remote id, sequence number)."""
        ref = (reference or "").strip()
        if ref.isdigit():
            return int(ref), None
        # Only real backoffice URLs carry the numeric id: sequence numbers
        # like FT OSI-A/35 also end in digits and must not be misread.
        if re.match(r"https?://", ref):
            url_match = re.search(r"/(\d+)/?(?:\.json)?$", ref)
            if url_match:
                return int(url_match.group(1)), None
        sequence = re.sub(r"^(FT|FR|FS|NC|ND|RG)\s+", "", ref).strip()
        return None, sequence

    def _fetch_pdf_on_cancel(self, document):
        if self.code != "invoicexpress":
            return super()._fetch_pdf_on_cancel(document)
        # Annulment regenerates the PDF asynchronously: the immediate
        # fetch always answers 202, so it is only attempted on demand
        # (Print), when the copy has had time to render.
        return False

    def _get_fiscal_document_pdf(self, document, remote_id=None):
        if self.code != "invoicexpress":
            return super()._get_fiscal_document_pdf(document, remote_id=remote_id)
        document.ensure_one()
        document.check_access("read")
        remote_id = remote_id or document.l10n_pt_doc_id
        if not remote_id:
            return
        # The provider field is live-computed on payments and comes up
        # empty once a cancel unreconciled the settled invoices; the
        # registry row for this remote_id still records the issuer.
        provider = document.l10n_pt_doc_provider_id or (
            document._l10n_pt_registry_provider(remote_id=remote_id)
        )
        # Row identity carries no account semantics: documents keep
        # pointing at the row that was current when they were issued,
        # while companies may have moved to their own account rows
        # since — the migration deliberately does not re-point them.
        # What matters is the issuer's adapter; the fetch itself
        # resolves the account through the document's company.
        if provider.code != "invoicexpress":
            return
        if document._name in ("account.move", "account.payment"):
            config = self._invoicexpress_historical_config(
                document.journal_id, document, remote_id, require_account=True
            )
        else:
            config = document.journal_id
        return self._fetch_document_pdf(config, remote_id)

    def _fetch_document_pdf(self, config, remote_id):
        """Download a remote document's PDF through the pdf endpoint.

        ``config`` is the resolved credentials dict or the credentials
        carrier — a journal for accounting documents, an operation type
        for transport documents. Returns the PDF bytes or ``None`` when
        unavailable; a 202 means the provider is still generating it and
        surfaces as a UserError.
        """
        try:
            response = self._call(
                config, f"api/pdf/{remote_id}.json", "GET", raise_errors=False
            )
        except requests.exceptions.JSONDecodeError:
            return
        if response.status_code == 202:
            raise L10nPtPdfPendingError(
                self.env._(
                    "The InvoiceXpress PDF is still being generated. "
                    "Try again in a moment."
                )
            )
        if response.status_code != 200:
            return
        try:
            payload = response.json()
        except ValueError:
            return
        output = payload.get("output") if isinstance(payload, dict) else None
        pdf_url = output.get("pdfUrl") if isinstance(output, dict) else None
        if not isinstance(pdf_url, str):
            return
        return self._l10n_pt_download_pdf_url(pdf_url)

    def _l10n_pt_is_trusted_pdf_host(self, hostname):
        if self.code != "invoicexpress":
            return super()._l10n_pt_is_trusted_pdf_host(hostname)
        return bool(
            hostname == "invoicexpress.com"
            or hostname.endswith(".invoicexpress.com")
            or INVOICEXPRESS_S3_HOST.fullmatch(hostname)
        )

    # -- Receipts (RG) -------------------------------------------------------

    def _invoicexpress_matching_draft_id(self, move, doctype, config):
        if (
            move.invoicexpress_draft_account == config["account_name"].lower()
            and move.invoicexpress_draft_doc_type == doctype
        ):
            return move.invoicexpress_draft_id
        return False

    def _sync_remote_draft(self, move, doctype, *, config=None):
        """Create or refresh the remote draft mirroring the move content.

        Returns the remote draft id. A draft deleted on the backend is
        recreated transparently.
        """
        config = config or self._get_config(move.journal_id)
        payload = move._prepare_invoicexpress_vals(config=config)
        draft_id = self._invoicexpress_matching_draft_id(move, doctype, config)
        if draft_id:
            response = self._call(
                config,
                f"{doctype}s/{draft_id}.json",
                "PUT",
                payload=payload,
                raise_errors=False,
            )
            if response.status_code == 200:
                return draft_id
            if response.status_code != 404:
                raise exceptions.UserError(
                    self.env._(
                        "InvoiceXpress error %(code)s updating the draft: %(error)s",
                        code=response.status_code,
                        error=response.text,
                    )
                )
        response = self._call(config, f"{doctype}s.json", "POST", payload=payload)
        values = response.json().get(doctype) or {}
        remote_id = values.get("id")
        if not remote_id:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response "
                    "is missing the document id."
                )
            )
        move.write(
            {
                "invoicexpress_draft_id": str(remote_id),
                "invoicexpress_draft_account": config["account_name"].lower(),
                "invoicexpress_draft_doc_type": doctype,
            }
        )
        return move.invoicexpress_draft_id

    def _delete_remote_draft(self, move):
        """Best-effort deletion of the remote draft mirroring the move.

        The draft preview is a disposable artifact — a provider outage
        must never block the local cancel or delete, so failures only
        log. The InvoiceXpress API has no DELETE for documents, but
        drafts accept a ``deleted`` state transition.
        """
        move.ensure_one()
        draft_id = move.invoicexpress_draft_id
        if not draft_id:
            return
        try:
            # The stored draft type decides the endpoint — the move's
            # current type may have changed since the preview. Only a
            # draft verifiably mirrored on the connected account is
            # deleted; anything else is left for its own account.
            doctype = move.invoicexpress_draft_doc_type
            if doctype in INVOICEXPRESS_DOC_TYPES.values():
                config = self._get_config(move.journal_id)
                if self._invoicexpress_matching_draft_id(move, doctype, config):
                    response = self._call(
                        config,
                        f"{doctype}s/{draft_id}/change-state.json",
                        "PUT",
                        payload={"invoice": {"state": "deleted"}},
                        raise_errors=False,
                    )
                    if response.status_code != 200:
                        _logger.warning(
                            "InvoiceXpress draft %s deletion answered %s",
                            draft_id,
                            response.status_code,
                        )
        except Exception:
            _logger.warning(
                "Failed deleting InvoiceXpress draft %s", draft_id, exc_info=True
            )
        move._invoicexpress_clear_draft()

    def _create_receipt(self, payment):
        """Issue the RG receipts liquidating the payment's invoices.

        InvoiceXpress receipts are per-document: each one is created by
        registering a (partial) payment on the liquidated invoice
        through ``POST /documents/{id}/partial_payments.json``. A
        payment settling several invoices therefore issues one receipt
        per invoice; the payment's document pointer ends on the last
        one and the fiscal registry carries the full list.
        """
        payment.ensure_one()
        if payment.l10n_pt_doc_id:
            return
        lines = payment._l10n_pt_receipt_lines()
        if not lines:
            # ``action_post`` reaches here before any reconciliation
            # exists; the receipt is issued later by the partial
            # reconcile hook once the settled documents are known.
            return
        journal = payment._l10n_pt_fiscal_journal()
        if not self._is_available(journal):
            raise exceptions.UserError(
                self.env._(
                    "InvoiceXpress is not configured for journal %(journal)s: "
                    "set the account name and API key on the company.",
                    journal=journal.display_name,
                )
            )
        # Validate every allocation before the first remote receipt. A local
        # rollback cannot undo a receipt issued for an earlier allocation.
        configs = {
            move: self._invoicexpress_historical_config(
                journal, move, move.l10n_pt_doc_id, require_account=True
            )
            for move in sorted(lines, key=lambda m: (m.date, m.id))
        }
        for index, (move, config) in enumerate(configs.items()):
            amount = lines[move]
            remote_id, doc_number, permalink = self._send_receipt(
                journal, payment, move, amount, config=config
            )
            payment._l10n_pt_store_document(
                remote_id,
                doc_number,
                additional=bool(index),
                extra={"invoicexpress_issued_account": config["account_name"].lower()},
            )
            payment._l10n_pt_record_issued_receipt(
                self.code,
                config["account_name"].lower(),
                "RG",
                remote_id,
                doc_number,
                amount=amount,
                preview_url=permalink,
            )

    def _send_receipt(self, journal, payment, move, amount, *, config):
        """Register the (partial) payment on one invoice and return the
        created receipt's id, number and permalink."""
        partial_payment = {
            "amount": amount,
            "payment_date": payment.date.strftime("%d/%m/%Y"),
            "payment_mechanism": self._receipt_mechanism(payment),
        }
        # The receipt follows the liquidated invoice's series: the
        # invoice's recorded series identifies its collection — through
        # the family pointer or the legacy metadata — and the RG
        # counterpart mirror resolves the typed series. The live
        # revalidation confirms the registration, and the série name
        # goes in the payload — the partial-payments API takes no
        # sequence id. No series on the invoice omits the field
        # entirely.
        invoice_series = move.l10n_pt_doc_series_id
        if invoice_series:
            if (
                invoice_series.provider_id != self
                or invoice_series.company_id != move.company_id
            ):
                raise exceptions.UserError(
                    self.env._(
                        "The invoice series does not belong to this "
                        "company's InvoiceXpress provider."
                    )
                )
            collection_id = invoice_series.family_id.remote_code or (
                invoice_series.metadata or {}
            ).get("collection_id")
            series = self._invoicexpress_collection_series(
                move.company_id, collection_id, invoice_series.code, "RG"
            )
            remote = self._validate_series_live(journal, series, "RG", move)
            if remote.get("serie"):
                partial_payment["serie"] = remote["serie"]
        if payment.memo or payment.payment_reference:
            partial_payment["note"] = payment.memo or payment.payment_reference
        # Partial payments have no proprietary_uid idempotency like
        # document issuance: a failure after the remote registration —
        # a rollback, a crash, a restart — loses the local link while
        # the receipt stands, and retrying hits a settled invoice. The
        # key scoped to the payment/invoice pair makes any retry replay
        # the original registration instead of duplicating or failing.
        dbuuid = self.env["ir.config_parameter"].sudo().get_str("database.uuid")
        idempotency_key = f"odoo-{dbuuid[:8]}-receipt-{payment.id}-{move.id}"
        response = self._call(
            config,
            f"documents/{move.l10n_pt_doc_id}/partial_payments.json",
            "POST",
            headers={"Idempotency-Key": idempotency_key},
            payload={"partial_payment": partial_payment},
        ).json()
        values = response.get("receipt") or {}
        remote_id = values.get("id")
        seqnum = values.get("inverted_sequence_number")
        if not remote_id or not seqnum:
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response "
                    "is missing the receipt identifier or sequence number."
                )
            )
        return remote_id, f"RG {seqnum}", values.get("permalink")

    def _annul_unregistered_document(self, document):
        # Rows are written best-effort at issuance; when none exist the
        # remote document is still voided from the source pointer so the
        # cancel does not leave an orphan behind.
        if self.code != "invoicexpress":
            return super()._annul_unregistered_document(document)
        document.ensure_one()
        reason = self._l10n_pt_cancel_reason()
        if document._name == "account.payment":
            # The cancel cascade can void twice (the state write and its
            # recompute both pass through the payment write hook); the
            # audit timestamp is the local record of the first annulment.
            if not document.l10n_pt_doc_id or document.l10n_pt_doc_cancelled_date:
                return
            self._void_remote_receipt(document, document.l10n_pt_doc_id, reason)
            return self._cancel_fiscal_document_record(document)
        if document._name != "account.move":
            return super()._annul_unregistered_document(document)
        if not document.l10n_pt_doc_id:
            return
        doctype = document.invoicexpress_remote_doc_type or INVOICEXPRESS_DOC_TYPES.get(
            document.l10n_pt_doc_type
        )
        if not doctype:
            # The remote document exists but its type cannot be mapped —
            # refusing beats silently orphaning it on the provider.
            raise exceptions.UserError(
                self.env._(
                    "Cannot cancel the remote document of %(doc)s: %(type)s "
                    "is not a supported InvoiceXpress document type.",
                    doc=document.display_name,
                    type=document.l10n_pt_doc_type or self.env._("none"),
                )
            )
        self._void_remote_invoice(document, doctype, document.l10n_pt_doc_id)
        return self._cancel_fiscal_document_record(document)

    def _void_remote_receipt(self, payment, remote_id, reason, *, fiscal_document=None):
        # Idempotent like _void_remote_invoice: a receipt already
        # cancelled remotely counts as voided so retries do not fail.
        config = self._invoicexpress_historical_config(
            payment.journal_id,
            payment,
            remote_id,
            fiscal_document=fiscal_document,
            require_account=True,
        )
        if self._remote_document_status(config, "receipt", remote_id) == "canceled":
            return
        self._call(
            config,
            f"receipts/{remote_id}/change-state.json",
            "PUT",
            payload={"receipt": {"state": "canceled", "message": reason}},
            raise_errors=True,
        )

    @staticmethod
    def _receipt_mechanism(payment):
        """Map the Odoo payment method to the SAF-T payment mechanism."""
        code = payment.payment_method_line_id.payment_method_id.code
        if code in ("check_printing", "pdc"):
            return "CH"
        return "NU" if payment.journal_id.type == "cash" else "TB"

    # -- InvoiceXpress extras -------------------------------------------------

    def _settle_document(self, document):
        """Mark the provider document as paid/settled."""
        self.ensure_one()
        if self.code != "invoicexpress":
            return
        # Legacy VAT MOSS documents keep their remote vocabulary on the
        # move; everything else resolves from the AT document type.
        doctype = document.invoicexpress_remote_doc_type or INVOICEXPRESS_DOC_TYPES.get(
            document.l10n_pt_doc_type
        )
        if not doctype or not document.l10n_pt_doc_id:
            return
        try:
            config = self._invoicexpress_historical_config(
                document.journal_id,
                document,
                document.l10n_pt_doc_id,
                require_account=True,
            )
        except exceptions.UserError as error:
            # Settlement follows a local reconciliation; an account refusal
            # must not undo it or send a request to another account.
            _logger.warning(
                "InvoiceXpress settlement skipped for move %s: %s",
                document.id,
                error,
            )
            return
        response = self._call(
            config,
            f"{doctype}s/{document.l10n_pt_doc_id}/change-state.json",
            "PUT",
            payload={"invoice": {"state": "settled"}},
            raise_errors=True,
        ).json()
        if not response.get(doctype, {}).get("inverted_sequence_number"):
            raise exceptions.UserError(
                self.env._(
                    "Something went wrong: the InvoiceXpress response"
                    " is missing a sequence number."
                )
            )
        document.message_post(
            body=self.env._("InvoiceXpress record has been modified to Paid.")
        )

    def _cancel_fiscal_document_row(self, fiscal_document):
        if self.code != "invoicexpress":
            return super()._cancel_fiscal_document_row(fiscal_document)
        document = fiscal_document._get_source_record()
        if not document:
            return super()._cancel_fiscal_document_row(fiscal_document)
        if (
            document._name == "account.payment"
            and fiscal_document.document_kind == "receipt"
            and fiscal_document.doc_remote_id
        ):
            reason = self._l10n_pt_cancel_reason()
            self._void_remote_receipt(
                document,
                fiscal_document.doc_remote_id,
                reason,
                fiscal_document=fiscal_document,
            )
        elif document._name == "account.move":
            doctype = (
                INVOICEXPRESS_DOC_TYPES.get(fiscal_document.doc_type)
                or document.invoicexpress_remote_doc_type
            )
            if not doctype or not fiscal_document.doc_remote_id:
                return super()._cancel_fiscal_document_row(fiscal_document)
            self._void_remote_invoice(
                document,
                doctype,
                fiscal_document.doc_remote_id,
                fiscal_document=fiscal_document,
            )
        else:
            return super()._cancel_fiscal_document_row(fiscal_document)
        fiscal_document._record_cancellation()

    def _void_remote_invoice(
        self, document, doctype, remote_id, *, fiscal_document=None
    ):
        """Void one remote invoice-family document; already-canceled
        counts as voided so retries stay idempotent."""
        config = self._invoicexpress_historical_config(
            document.journal_id,
            document,
            remote_id,
            fiscal_document=fiscal_document,
            require_account=True,
        )
        if self._remote_document_status(config, doctype, remote_id) == "canceled":
            return
        # The API requires a cancellation reason; the cancel wizard
        # supplies it via context, other callers get the generic fallback.
        reason = self._l10n_pt_cancel_reason()
        if len(reason) > 50:
            raise exceptions.UserError(
                self.env._(
                    "The cancellation reason is longer than 50 characters; "
                    "shorten it before cancelling %(doc)s.",
                    doc=document.display_name,
                )
            )
        self._call(
            config,
            f"{doctype}s/{remote_id}/change-state.json",
            "PUT",
            payload={"invoice": {"state": "canceled", "message": reason}},
            raise_errors=True,
        )

    def _remote_document_status(self, config, doctype, remote_id):
        """Remote status of one document ("final", "canceled", ...).

        ``config`` is the resolved credentials dict or the credentials
        carrier — a journal for accounting documents, an operation type
        for transport documents. Returns the remote ``status`` (``"final"``,
        ``"canceled"``, ...), or ``None`` when the document cannot be
        read (non-200 or unparsable payload); transport failures still
        raise ``UserError``. Callers treat ``None`` as "attempt the
        transition anyway" so the API reports the real error.
        """
        detail = self._call(
            config, f"{doctype}s/{remote_id}.json", "GET", raise_errors=False
        )
        if detail.status_code != 200:
            return None
        try:
            values = detail.json().get(doctype)
        except ValueError:
            return None
        if not isinstance(values, dict):
            return None
        status = values.get("status")
        return status if isinstance(status, str) else None
