# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.l10n_pt_account_invoicexpress.models.account_invoicexpress import (
    JOURNAL_DOC_TYPES,
)

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    # active_test=False: inactive mirrors still belong to their family —
    # archival is a local flag, not a family change.
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    Series = env["l10n_pt.fiscal.series"].sudo()
    Family = env["l10n_pt.fiscal.series.family"].sudo()
    Journal = env["account.journal"].sudo()

    # Mirrors -> family: the provider collection id carried in the
    # series metadata is the family identity; the serie code is its
    # display label. Only mirrors that already carry collection data
    # migrate — nothing is guessed.
    for series in Series.search([("provider_id.code", "=", "invoicexpress")]):
        collection_id = (series.metadata or {}).get("collection_id")
        if not collection_id:
            continue
        remote_code = str(collection_id)
        family = Family.search(
            [
                ("provider_id", "=", series.provider_id.id),
                ("company_id", "=", series.company_id.id),
                ("remote_code", "=", remote_code),
            ],
            limit=1,
        )
        if not family:
            family = Family.create(
                {
                    "provider_id": series.provider_id.id,
                    "company_id": series.company_id.id,
                    "remote_code": remote_code,
                    "name": series.code or series.name,
                }
            )
        elif family.name != (series.code or series.name):
            family.name = series.code or series.name
        if series.family_id != family:
            series.family_id = family

    # Journals -> family: legacy per-type pins migrate only when they
    # unambiguously agree on one family matching the journal's provider
    # and company, with the invoice pin consistent with the configured
    # invoice type. Anything else keeps its pins and raises the review
    # flag — the migration never guesses.
    journals = Journal.search(
        [
            ("type", "=", "sale"),
            ("l10n_pt_doc_provider_id.code", "=", "invoicexpress"),
            ("l10n_pt_doc_series_family_id", "=", False),
            ("invoicexpress_series_family_review", "=", False),
        ]
    )
    for journal in journals:
        pins = (
            journal.l10n_pt_doc_series_invoice_id
            | journal.l10n_pt_doc_series_credit_note_id
            | journal.l10n_pt_doc_series_debit_note_id
            | journal.l10n_pt_doc_series_receipt_id
        )
        if not pins:
            continue
        pin_families = [pin.family_id for pin in pins]
        family = Family.browse()
        if (
            all(pin_families)
            and len({pin_family.id for pin_family in pin_families}) == 1
        ):
            family = pin_families[0]
        invoice_pin = journal.l10n_pt_doc_series_invoice_id
        expected_type = JOURNAL_DOC_TYPES.get(journal.invoicexpress_doc_type)
        type_agrees = not invoice_pin or (
            expected_type and invoice_pin.doc_type == expected_type
        )
        if (
            family
            and family.provider_id == journal.l10n_pt_doc_provider_id
            and family.company_id == journal.company_id
            and type_agrees
        ):
            journal.l10n_pt_doc_series_family_id = family.id
        else:
            journal.invoicexpress_series_family_review = True
            _logger.warning(
                "Journal %s (%s) keeps ambiguous legacy series pins; "
                "review and select a series family.",
                journal.id,
                journal.display_name,
            )
