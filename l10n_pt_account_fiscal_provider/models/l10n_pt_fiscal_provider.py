# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from typing import ClassVar

from odoo import fields, models


class L10nPtFiscalProvider(models.Model):
    _inherit = "l10n_pt.fiscal.provider"

    # Document generation eagerness, one policy per document family.
    # The account families live here; stock and sale add their own
    # (guide_policy, quotation_policy) in their modules. Each value
    # encodes both the issuance timing and the PDF fetch behavior;
    # see readme/SPECS.md "Issuance and PDF-fetch eagerness".
    invoice_policy = fields.Selection(
        selection=[("automatic", "Automatic"), ("manual", "Manual")],
        string="Invoices PDF",
        default="automatic",
        required=True,
        help="Invoice issuance is always automatic at posting and blocking. "
        "This chooses when the certified PDF is fetched: Automatic polls the "
        "provider right after issuance; Manual fetches on print demand or "
        "through the explicit retry, keeping posting fast.",
    )
    receipt_policy = fields.Selection(
        selection=[
            ("automatic", "Automatic"),
            ("on_print", "On Print"),
            ("manual", "Manual"),
        ],
        string="Receipts",
        default="automatic",
        required=True,
        help="Automatic: issue at payment posting or reconciliation, "
        "blocking on failure, and poll the PDF. On Print: printing the "
        "receipt issues it best-effort. Manual: receipts are only issued "
        "through the explicit action and printing is blocked until then.",
    )

    # Common ``account.move`` ``move_type`` → AT document type mapping
    # shared by adapters; ``_get_document_type`` implementations return
    # the subset they support, or override entirely for other source
    # models or vocabularies.
    _account_move_doc_types: ClassVar[dict] = {
        "out_invoice": "FT",
        "out_refund": "NC",
    }

    def _auto_create_payment_receipts(self, journal):
        """Whether payment receipts are automatically issued for a journal.

        Automatic issuance happens when payments are posted or reconciled.
        Providers returning ``False`` keep payments and explicit issuance
        untouched.
        """
        return True
