# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    l10n_pt_faturacerto_serie_ft = fields.Char(
        string="FaturaCerto FT Series",
        help="Default series code (e.g. FT2026A) for invoices; a series "
        "picked on the document overrides it. Empty resolves the active, "
        "AT-communicated FT series at issuance time.",
        copy=False,
    )
    l10n_pt_faturacerto_serie_nc = fields.Char(
        string="FaturaCerto NC Series",
        help="Default series code for credit notes; a series picked on "
        "the document overrides it. Empty resolves the active, "
        "AT-communicated NC series at issuance time.",
        copy=False,
    )
    l10n_pt_faturacerto_serie_rg = fields.Char(
        string="FaturaCerto RG Series",
        help="Series code for receipts issued when invoices are paid. "
        "Empty resolves the active, AT-communicated RG series.",
        copy=False,
    )
    l10n_pt_faturacerto_issue_receipts = fields.Boolean(
        string="Issue FaturaCerto Receipts",
        help="Issue a fiscal receipt (RG) when an invoice paid through "
        "FaturaCerto is fully paid in Odoo.",
    )
    l10n_pt_faturacerto_receipt_method = fields.Selection(
        [
            ("transferencia", "Bank transfer"),
            ("numerario", "Cash"),
            ("multibanco", "Multibanco"),
            ("cartao", "Card"),
            ("mbway", "MB WAY"),
            ("cheque", "Cheque"),
            ("gateway", "Payment gateway"),
        ],
        string="FaturaCerto Receipt Method",
        default="transferencia",
        required=True,
    )
    l10n_pt_faturacerto_selected = fields.Boolean(
        compute="_compute_l10n_pt_faturacerto_selected"
    )

    @api.depends("l10n_pt_doc_provider_id")
    def _compute_l10n_pt_faturacerto_selected(self):
        for journal in self:
            journal.l10n_pt_faturacerto_selected = (
                journal.l10n_pt_doc_provider_id.code == "faturacerto"
            )

    @api.depends(
        "l10n_pt_doc_provider_id",
        "type",
        "country_code",
        "company_id",
        "l10n_pt_faturacerto_issue_receipts",
        "company_id.l10n_pt_faturacerto_api_key",
        "company_id.l10n_pt_faturacerto_environment",
    )
    def _compute_l10n_pt_doc_enabled(self):
        # Extend the base dependencies so key/environment changes refresh
        # the flag that gates provider issuance.
        return super()._compute_l10n_pt_doc_enabled()
