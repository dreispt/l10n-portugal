# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, exceptions, fields, models
from odoo.tools import LazyTranslate

_lt = LazyTranslate(__name__)

# (doc_type, label, AT document class) in selection order.
_AT_DOCUMENT_TYPES = (
    ("FT", _lt("Invoice (FT)"), "SI"),
    ("FS", _lt("Simplified Invoice (FS)"), "SI"),
    ("FR", _lt("Invoice-Receipt (FR)"), "SI"),
    ("NC", _lt("Credit Note (NC)"), "SI"),
    ("ND", _lt("Debit Note (ND)"), "SI"),
    ("RC", _lt("Cash VAT Receipt (RC)"), "PY"),
    ("RG", _lt("Receipt (RG)"), "PY"),
    ("GT", _lt("Transport Document (GT)"), "MG"),
    ("GR", _lt("Dispatch Document (GR)"), "MG"),
    ("GA", _lt("Asset Movement Document (GA)"), "MG"),
    ("GC", _lt("Consignment Document (GC)"), "MG"),
    ("GD", _lt("Return Document (GD)"), "MG"),
    ("CM", _lt("Table Query (CM)"), "WD"),
    ("CC", _lt("Consignment Credit (CC)"), "WD"),
    ("FC", _lt("Consignment Invoice (FC)"), "WD"),
    ("FO", _lt("Worksheet (FO)"), "WD"),
    ("NE", _lt("Order Note (NE)"), "WD"),
    ("OU", _lt("Other Document (OU)"), "WD"),
    ("OR", _lt("Quotation (OR)"), "WD"),
    ("PF", _lt("Proforma Invoice (PF)"), "WD"),
    ("RP", _lt("Premium or Premium Receipt (RP)"), "WD"),
    ("RE", _lt("Reversal or Reversal Receipt (RE)"), "WD"),
    ("CS", _lt("Coinsurance Allocation (CS)"), "WD"),
    ("LD", _lt("Leader Coinsurance Allocation (LD)"), "WD"),
    ("RA", _lt("Accepted Reinsurance (RA)"), "WD"),
)


class L10nPtFiscalSeriesFamily(models.Model):
    """Company-scoped grouping of typed fiscal series."""

    _name = "l10n_pt.fiscal.series.family"
    _description = "Fiscal Series Family"
    _order = "name, id"

    name = fields.Char(required=True)
    company_id = fields.Many2one("res.company", required=True)
    provider_id = fields.Many2one("l10n_pt.fiscal.provider", ondelete="restrict")
    remote_code = fields.Char(
        help="Provider-native collection identifier shared by the family's series.",
    )

    _unique_remote = models.Constraint(
        "UNIQUE(provider_id, company_id, remote_code)",
        "A fiscal series family can only be mirrored once per company.",
    )
    _check_remote_identity = models.Constraint(
        "CHECK ((provider_id IS NULL) = (NULLIF(remote_code, '') IS NULL))",
        "Specify both a provider and its remote series code, or neither.",
    )

    @api.constrains("company_id", "provider_id")
    def _check_member_series(self):
        # Archived series and series outside the current company filter still count.
        series = (
            self.env["l10n_pt.fiscal.series"].sudo().with_context(active_test=False)
        )
        series.search([("family_id", "in", self.ids)])._check_l10n_pt_series_family()

    @api.model
    def _selection_l10n_pt_doc_type(self):
        """AT document type codes; providers or localizations can extend the list."""
        return [
            (code, self.env._(label)) for code, label, _doc_class in _AT_DOCUMENT_TYPES
        ]

    @api.model
    def _l10n_pt_doc_class_for_type(self, doc_type):
        """Return the AT document class for a type, if known."""
        for code, _label, doc_class in _AT_DOCUMENT_TYPES:
            if code == doc_type:
                return doc_class
        return False


class L10nPtFiscalSeries(models.Model):
    """Legal document numbering series."""

    _name = "l10n_pt.fiscal.series"
    _description = "Legal Document Series"
    _order = "company_id, provider_code, doc_type, code, id"
    _check_company_auto = True

    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    provider_id = fields.Many2one(
        "l10n_pt.fiscal.provider",
        string="Legal Document Provider",
        ondelete="cascade",
        index=True,
    )
    provider_code = fields.Selection(
        related="provider_id.code",
        store=True,
        index=True,
        string="Provider",
    )
    remote_code = fields.Char(
        string="Provider Series Code",
        help="Provider-native series identifier sent at issuance.",
    )
    code = fields.Char(required=True)
    doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type",
        help="AT document type this series serves. Empty means the "
        "series serves every document type.",
    )
    family_id = fields.Many2one(
        "l10n_pt.fiscal.series.family",
        string="Series Family",
        ondelete="restrict",
        index=True,
        check_company=True,
    )
    doc_class = fields.Selection(
        [
            ("SI", "Invoices and Corrective Documents"),
            ("MG", "Transport Documents"),
            ("WD", "Working Documents"),
            ("PY", "Receipts"),
        ],
        string="Document Class",
        compute="_compute_doc_class",
        store=True,
    )
    name = fields.Char(required=True)
    active = fields.Boolean(default=True)

    _unique_remote = models.Constraint(
        "UNIQUE(provider_id, company_id, remote_code)",
        "A provider series can only be mirrored once per company.",
    )
    _check_remote_identity = models.Constraint(
        "CHECK ((provider_id IS NULL) = (NULLIF(remote_code, '') IS NULL))",
        "Specify both a provider and its remote series code, or neither.",
    )

    @api.depends("doc_type")
    def _compute_doc_class(self):
        families = self.env["l10n_pt.fiscal.series.family"]
        for series in self:
            series.doc_class = families._l10n_pt_doc_class_for_type(series.doc_type)

    @api.constrains("family_id", "provider_id", "company_id")
    def _check_l10n_pt_series_family(self):
        for series in self:
            if series.family_id and (
                series.family_id.provider_id != series.provider_id
                or series.family_id.company_id != series.company_id
            ):
                raise exceptions.ValidationError(
                    self.env._(
                        "A series must belong to its family's provider and company."
                    )
                )

    @api.model
    def _selection_l10n_pt_doc_type(self):
        return self.env["l10n_pt.fiscal.series.family"]._selection_l10n_pt_doc_type()
