# Copyright (C) 2021 Open Source Integrators
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, exceptions, fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    invoicexpress_doc_type = fields.Selection(
        [
            ("invoice", "Invoice (FT)"),
            ("invoice_receipt", "Invoice-Receipt (FR)"),
            ("simplified_invoice", "Simplified Invoice (FS)"),
            ("none", "No InvoiceXpress document"),
        ],
        string="Invoice Document Type",
        help="Select the type of legal invoice document"
        " to be created by InvoiceXpress.",
    )
    invoicexpress_provider_code = fields.Selection(
        related="l10n_pt_doc_provider_id.code"
    )
    invoicexpress_series_family_review = fields.Boolean(
        string="Review Legacy Series",
        readonly=True,
        copy=False,
    )

    @api.constrains(
        "l10n_pt_doc_provider_id",
        "invoicexpress_doc_type",
        "company_id",
    )
    def _check_invoicexpress_config(self):
        # A journal on the InvoiceXpress provider must be fully
        # configured; a partial setup would post invoices without a
        # legal document and no warning. Credentials live on the
        # provider account record.
        for journal in self.filtered(
            lambda j: j.l10n_pt_doc_provider_id.code == "invoicexpress"
        ):
            provider = journal.l10n_pt_doc_provider_id
            provider = provider._get_provider(
                "invoicexpress", company=journal.company_id
            )
            if (
                journal.invoicexpress_doc_type in (False, "none")
                or not provider
                or not provider._has_invoicexpress_account()
            ):
                raise exceptions.UserError(
                    self.env._(
                        "Journal %(journal)s uses the InvoiceXpress "
                        "provider: set the document type and configure "
                        "the account name and API key on the provider "
                        "record, or select another provider.",
                        journal=journal.display_name,
                    )
                )

    def _l10n_pt_doc_series(self, doc_type):
        self.ensure_one()
        # Legacy pins are retained for migration review, not used on sales journals.
        if self.type == "sale" and self.l10n_pt_doc_provider_id.code == "invoicexpress":
            return self.env["l10n_pt.fiscal.series"]
        return super()._l10n_pt_doc_series(doc_type)

    def write(self, vals):
        # Choosing a series family settles the legacy pins review.
        if vals.get("l10n_pt_doc_series_family_id"):
            vals = dict(vals, invoicexpress_series_family_review=False)
        return super().write(vals)
