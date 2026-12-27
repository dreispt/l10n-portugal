# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import requests

from odoo import api, exceptions, fields, models

from odoo.addons.l10n_pt_account_fiscal_provider.exceptions import (
    L10nPtPdfDownloadError,
)


class L10nPtFiscalDocument(models.Model):
    _inherit = "l10n_pt.fiscal.document"

    # The global ir.access restriction uses both `any` and `access`: Odoo
    # evaluates record-level access domains on sudoed records during direct
    # reads, and `access` explicitly reapplies the caller's order permissions.
    l10n_pt_sale_order_id = fields.Many2one(
        "sale.order",
        compute="_compute_l10n_pt_sale_order_id",
        store=True,
        index="btree_not_null",
        ondelete="restrict",
    )
    l10n_pt_sale_cancel_reason = fields.Char(
        string="Sales Document Cancellation Reason", readonly=True, copy=False
    )
    l10n_pt_sale_cancelled_by = fields.Many2one(
        "res.users", string="Cancelled By", readonly=True, copy=False
    )
    l10n_pt_sale_cancelled_date = fields.Datetime(
        string="Cancelled On", readonly=True, copy=False
    )
    payload_hash = fields.Char(
        readonly=True,
        copy=False,
        help="Hash of the fiscal payload issued for this document; a "
        "changed order payload means the stored PDF is stale.",
    )

    @api.depends("source_model", "source_id")
    def _compute_l10n_pt_sale_order_id(self):
        self._compute_source_link("l10n_pt_sale_order_id")

    def _source_models(self):
        return super()._source_models() + ("sale.order",)

    @api.model
    def default_get(self, field_names):
        # The security relation must only come from the source reference.
        vals = super().default_get(field_names)
        vals.pop("l10n_pt_sale_order_id", None)
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                model = vals.get("source_model")
                if "source_model" not in vals:
                    model = self.default_get(["source_model"]).get("source_model")
                self._l10n_pt_check_sale_registration(vals, model)
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            self.check_access("write")
            self._l10n_pt_check_sale_registration(vals, vals.get("source_model"))
            self._l10n_pt_check_no_sale_rows()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_l10n_pt_sale_rows(self):
        if not self.env.su:
            self._l10n_pt_check_no_sale_rows()

    def _record_cancellation(self):
        # Sales cancellations go through their dedicated provider workflow.
        self.check_access("write")
        self._l10n_pt_check_no_sale_rows()
        return super()._record_cancellation()

    def action_preview(self):
        # Check the caller's own access before returning a provider preview URL.
        self.check_access("read")
        return super().action_preview()

    def action_l10n_pt_open_sale_cancel(self):
        """Open the annulment wizard for a single active sales fiscal row."""
        self.ensure_one()
        self._l10n_pt_get_writable_sale_order()
        self._l10n_pt_check_sale_cancellable()
        view = self.env.ref(
            "l10n_pt_sale_fiscal_provider.l10n_pt_sale_fiscal_cancel_view_form"
        )
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Cancel Fiscal Sales Document"),
            "res_model": "l10n_pt.sale.fiscal.cancel",
            "view_mode": "form",
            "views": [(view.id, "form")],
            "target": "new",
            "context": {"default_fiscal_document_id": self.id},
        }

    def action_l10n_pt_retry_sale_pdf(self):
        """Retry the original provider's PDF for this active sales document."""
        self.ensure_one()
        order = self._l10n_pt_get_writable_sale_order()
        order.lock_for_update()
        self.lock_for_update()
        if self.state != "done":
            raise exceptions.UserError(
                self.env._("Only active fiscal sales documents can retry their PDF.")
            )
        provider = self._l10n_pt_get_original_sale_provider()
        if not provider._is_available(order):
            raise exceptions.UserError(
                self.env._(
                    "The original fiscal provider is not available for this order."
                )
            )
        downloaded = self._l10n_pt_fetch_sale_pdf(order, provider)
        if not downloaded:
            raise exceptions.UserError(
                self.env._("The provider's fiscal PDF is not ready. Try again later.")
            )
        return self.action_preview()

    def _l10n_pt_fetch_sale_pdf(self, order, provider):
        """Store a PDF only when the provider returns validated PDF bytes."""
        self.ensure_one()
        self.check_access("read")
        try:
            content = provider._get_sale_fiscal_document_pdf(order, self)
        except (
            L10nPtPdfDownloadError,
            exceptions.AccessError,
            exceptions.ValidationError,
        ):
            raise
        except exceptions.UserError as error:
            raise L10nPtPdfDownloadError(str(error)) from error
        except requests.RequestException as error:
            raise L10nPtPdfDownloadError(
                self.env._("The fiscal PDF could not be downloaded. Try again later.")
            ) from error
        if not isinstance(content, bytes) or not content.startswith(b"%PDF-"):
            return False
        # Serve the attachment under registry read access, not a public link.
        # The fixed attachment values and registry write are internal bookkeeping
        # for a row whose order access was checked above.
        privileged = self.sudo()
        privileged._create_pdf_attachment(f"{self.name}.pdf", content)
        return True

    def _l10n_pt_get_original_sale_provider(self):
        """Resolve the row's installed provider even if it is no longer configured."""
        self.ensure_one()
        provider = self.env["l10n_pt.fiscal.provider"]._get_provider(
            self.provider, company=self.company_id
        )
        if not provider or provider.code not in provider._provider_codes():
            raise exceptions.UserError(
                self.env._(
                    "The original fiscal provider %(provider)s is not installed.",
                    provider=self.provider,
                )
            )
        return provider.with_env(self.env)

    def _l10n_pt_get_writable_sale_order(self):
        """Return the authorized order of this row, without elevating access."""
        self.ensure_one()
        self.env["sale.order"]._l10n_pt_check_sales_group()
        self.check_access("read")
        order = self.l10n_pt_sale_order_id
        if not order:
            raise exceptions.UserError(self.env._("Select a fiscal sales document."))
        order.check_access("write")
        if self.company_id != order.company_id:
            raise exceptions.UserError(
                self.env._(
                    "The fiscal document and order must belong to the same company."
                )
            )
        return order

    def _l10n_pt_check_sale_cancellable(self):
        """Reject annulment if the selected document is not active."""
        if self.state != "done":
            raise exceptions.UserError(
                self.env._("Only an active fiscal sales document can be cancelled.")
            )

    def _l10n_pt_check_sale_registration(self, vals, model):
        """Prevent manual assignment of registry rows to sales orders."""
        if "l10n_pt_sale_order_id" in vals or model == "sale.order":
            raise exceptions.AccessError(
                self.env._("Sales fiscal documents can only be registered by issuance.")
            )

    def _l10n_pt_check_no_sale_rows(self):
        """Keep sales history outside the registry's generic mutation paths."""
        if self.sudo().filtered(lambda row: row.source_model == "sale.order"):
            raise exceptions.UserError(
                self.env._(
                    "Use the fiscal sales document workflow to manage this document."
                )
            )
