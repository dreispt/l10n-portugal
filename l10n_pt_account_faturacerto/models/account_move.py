# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import api, exceptions, fields, models

_logger = logging.getLogger(__name__)


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_pt_faturacerto_environment = fields.Selection(
        [("sandbox", "Sandbox"), ("production", "Production")],
        readonly=True,
        copy=False,
    )
    l10n_pt_faturacerto_credit_reason = fields.Char(
        string="FaturaCerto Credit Reason",
        copy=False,
    )
    l10n_pt_faturacerto_credit = fields.Boolean(
        compute="_compute_l10n_pt_faturacerto_credit"
    )
    l10n_pt_faturacerto_serie = fields.Selection(
        selection="_selection_l10n_pt_faturacerto_serie",
        string="FaturaCerto Series",
        copy=False,
        help="Series the document is issued on. Empty uses the journal "
        "default, or the newest active series when the journal has none.",
    )
    l10n_pt_faturacerto_selected = fields.Boolean(
        compute="_compute_l10n_pt_faturacerto_selected"
    )

    @api.depends("move_type", "l10n_pt_doc_provider_id")
    def _compute_l10n_pt_faturacerto_credit(self):
        for move in self:
            move.l10n_pt_faturacerto_credit = (
                move.move_type == "out_refund"
                and move.l10n_pt_doc_provider_id.code == "faturacerto"
            )

    @api.depends("l10n_pt_doc_provider_id")
    def _compute_l10n_pt_faturacerto_selected(self):
        for move in self:
            move.l10n_pt_faturacerto_selected = (
                move.l10n_pt_doc_provider_id.code == "faturacerto"
            )

    def _selection_l10n_pt_faturacerto_serie(self):
        # The options come from the live FaturaCerto series list; the field
        # is only meaningful on draft invoices and credit notes, so every
        # other case returns early without a network call.
        move = self[:1]
        if (
            not move
            or move.state != "draft"
            or move.l10n_pt_doc_provider_id.code != "faturacerto"
        ):
            return []
        provider = move._l10n_pt_provider()
        doc_type = provider is not None and provider.get_document_type(move)
        if doc_type not in ("FT", "NC"):
            return []
        try:
            candidates = provider._series_candidates(move, doc_type)
        except Exception as error:  # noqa: BLE001 - degrade to automatic
            _logger.info(
                "FaturaCerto series list unavailable for %s: %s",
                move.display_name,
                error,
            )
            return [("", self.env._("Automatic"))]
        options = [("", self.env._("Automatic"))]
        seen = set()
        for serie in sorted(
            candidates,
            key=lambda serie: (serie.get("ano") or 0, serie.get("id") or 0),
            reverse=True,
        ):
            code = serie.get("codigo")
            if not code or code in seen:
                continue
            seen.add(code)
            ano = serie.get("ano")
            options.append((code, f"{code} ({ano})" if ano else code))
        return options

    def write(self, vals):
        # The environment decides which FaturaCerto API issued the document;
        # changing it after issuance would point PDF/settle/cancel calls at
        # the wrong account.
        if "l10n_pt_faturacerto_environment" in vals and self.filtered(
            "l10n_pt_doc_id"
        ):
            raise exceptions.UserError(
                self.env._(
                    "The FaturaCerto environment cannot be changed on an "
                    "issued document."
                )
            )
        return super().write(vals)

    def _post(self, soft=True):
        # The framework only validates inside create_document, after the
        # moves are posted; run the provider checks here so a document that
        # cannot be issued fails while the move is still a draft.
        today = fields.Date.context_today(self) if soft else None
        for move in self:
            if not (
                move.state == "draft"
                and move.is_sale_document()
                and (not soft or not move.date or move.date <= today)
            ):
                continue
            if (
                move.l10n_pt_doc_enabled
                and move.l10n_pt_doc_provider_id.code == "faturacerto"
                and not move.l10n_pt_doc_id
                and (provider := move._l10n_pt_provider()) is not None
            ):
                provider._check_document_before_issue(move)
        return super()._post(soft=soft)
