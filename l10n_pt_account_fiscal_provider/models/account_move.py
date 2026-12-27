# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import logging
from typing import ClassVar

from markupsafe import Markup

from odoo import Command, api, exceptions, fields, models
from odoo.tools import SQL
from odoo.tools.misc import format_datetime

from ..exceptions import L10nPtPdfDownloadError

_logger = logging.getLogger(__name__)


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ("account.move", "l10n_pt.fiscal.provider.mixin")

    # Snapshot fields: provider and type are set at creation (or by an explicit
    # journal-provider refresh) instead of being recomputed from the journal.
    l10n_pt_doc_provider_id = fields.Many2one(compute=None)
    l10n_pt_doc_type = fields.Selection(
        selection="_selection_l10n_pt_doc_type", compute=None
    )
    l10n_pt_doc_series_type = fields.Char(compute="_compute_l10n_pt_doc_series_types")
    l10n_pt_doc_series_sibling_type = fields.Char(
        compute="_compute_l10n_pt_doc_series_types"
    )
    l10n_pt_doc_loading_partner_id = fields.Many2one(
        "res.partner",
        string="Transport Loading Address",
        help="Address where the goods are loaded for transport, printed "
        "in the transport mentions. Empty uses the company address.",
    )
    l10n_pt_doc_is_valid_transport = fields.Boolean(
        string="Valid as Transport Document",
        help="The invoice doubles as a transport document: enabling "
        "prepends the transport mentions required by law (loading "
        "place, unloading place, transport date and time) to the "
        "observations, so they print on the fiscal document.",
    )

    # Series families by Odoo document type: invoices admit FT and FR
    # (invoice-receipt, the paid-at-issuance alternative); credit
    # notes admit NC. The picker is limited by the Odoo type — not the
    # derived AT type — so an FR pick does not hide the FT series.
    _l10n_pt_doc_series_families: ClassVar[dict] = {
        "out_invoice": ("FT", "FR"),
        "out_refund": ("NC",),
    }

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        field = "l10n_pt_doc_is_valid_transport"
        # A field default also runs during schema initialization, before
        # the company setting's column may exist.
        if field in fields_list and field not in defaults:
            defaults[field] = self.env.company.l10n_pt_doc_is_valid_transport_default
        return defaults

    @api.depends("move_type", "journal_id", "l10n_pt_doc_provider_id")
    def _compute_l10n_pt_doc_enabled(self):
        for move in self:
            provider = move._l10n_pt_provider()
            move.l10n_pt_doc_enabled = (
                move.is_sale_document()
                and provider is not None
                and provider.active
                and bool(provider._is_available(move.journal_id))
            )

    @api.depends("move_type")
    def _compute_l10n_pt_doc_series_types(self):
        # debit_origin_id is localization-provided (not a core field),
        # so it cannot be a depends trigger; it is set at creation,
        # before these computes run.
        for move in self:
            if (
                "debit_origin_id" in move._fields
                and move.debit_origin_id
                and move.move_type == "out_invoice"
            ):
                family = ("ND",)
            else:
                family = self._l10n_pt_doc_series_families.get(move.move_type, ())
            move.l10n_pt_doc_series_type = family[0] if family else False
            move.l10n_pt_doc_series_sibling_type = (
                family[1] if len(family) > 1 else False
            )

    @api.depends(
        "l10n_pt_doc_enabled",
        "l10n_pt_doc_provider_id",
        "l10n_pt_doc_type",
        "l10n_pt_doc_series_id",
        "journal_id",
        "journal_id.l10n_pt_doc_provider_id",
        "move_type",
        "state",
    )
    def _compute_l10n_pt_doc_series_enabled(self):
        # The picker only needs the journal's provider configured —
        # issuance revalidates availability — and stays visible for a
        # stored pick even after the journal provider is removed, so
        # the choice can be reviewed or cleared.
        for move in self:
            provider = move._l10n_pt_provider()
            move.l10n_pt_doc_series_enabled = bool(
                move.l10n_pt_doc_series_id
                or (
                    move.is_sale_document()
                    and move.journal_id.l10n_pt_doc_provider_id.active
                    and provider
                    and provider._supports_document_series(move)
                )
            )

    @api.depends("restrict_mode_hash_table", "state")
    def _compute_show_reset_to_draft_button(self):
        res = super()._compute_show_reset_to_draft_button()
        # Provider generated documents can't be set to Draft
        self.filtered("l10n_pt_doc_id").write({"show_reset_to_draft_button": False})
        return res

    @api.depends()
    def _compute_l10n_pt_pdf_uncertified(self):
        for move in self:
            move.l10n_pt_pdf_uncertified = bool(
                move._l10n_pt_uses_provider_pdf() and not move.invoice_pdf_report_id
            )

    @api.depends("reconciled_payment_ids.l10n_pt_fiscal_document_ids")
    def _compute_l10n_pt_fiscal_document_count(self):
        super()._compute_l10n_pt_fiscal_document_count()
        # Receipts belong to payments but are in the invoice's smart button.
        payment_counts = {
            payment.id: len(payment.l10n_pt_fiscal_document_ids)
            for payment in self.reconciled_payment_ids
        }
        for move in self:
            move.l10n_pt_fiscal_document_count += sum(
                payment_counts[payment.id] for payment in move.reconciled_payment_ids
            )

    def action_print_pdf(self):
        # Issued documents print the stored provider PDF; when it cannot
        # be fetched the report renders a marked uncertified copy. A
        # cancelled document never prints a substitute: the annulled PDF
        # may still be generating, so the error must reach the user.
        if self._l10n_pt_uses_provider_pdf():
            try:
                self._l10n_pt_ensure_document_pdf()
            except L10nPtPdfDownloadError:
                if self.state == "cancel":
                    raise
                _logger.info(
                    "Provider PDF unavailable for %s; printing uncertified copy",
                    self.name,
                )
        elif self.state == "draft" and (action := self._l10n_pt_draft_preview_action()):
            # Drafts of provider documents print the provider-rendered
            # preview when the adapter supports server-side drafts;
            # anything unsupported or broken falls back to the native
            # draft render.
            return action
        return super().action_print_pdf()

    def _l10n_pt_draft_preview_action(self):
        """Download action for the provider-rendered draft preview.

        Only a single draft with a resolvable provider qualifies;
        provider UserErrors (e.g. the preview is still generating)
        propagate so the user retries, while unexpected failures fall
        back to the native render.
        """
        if len(self) != 1:
            return None
        provider = self._l10n_pt_provider()
        if provider is None:
            return None
        try:
            content = provider._get_draft_document_pdf(self)
        except exceptions.UserError:
            raise
        except Exception:
            _logger.info(
                "Draft preview failed for %s; printing native copy",
                self.display_name,
                exc_info=True,
            )
            return None
        if not content:
            return None
        name = "draft-preview.pdf"
        attachment = self.env["ir.attachment"].search(
            [
                ("res_model", "=", self._name),
                ("res_id", "=", self.id),
                ("name", "=", name),
            ],
            limit=1,
        )
        if attachment:
            attachment.raw = content
        else:
            attachment = self._l10n_pt_create_pdf_attachment(name, content)
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "self",
        }

    def action_l10n_pt_print_pdf(self):
        # Core hides Print on cancelled moves; provider documents keep
        # it so the annulled PDF downloads on demand. A missing PDF
        # raises instead of rendering an uncertified substitute.
        self.ensure_one()
        attachment = self._l10n_pt_ensure_document_pdf()
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "self",
        }

    def _l10n_pt_uses_provider_pdf(self):
        self.ensure_one()
        return (
            self.is_sale_document()
            and (self.l10n_pt_doc_provider_id or self.l10n_pt_doc_id)
            and (
                self.state == "posted"
                # A cancelled move keeps serving the provider PDF — the
                # annulled copy stored at cancel time.
                or (self.state == "cancel" and bool(self.l10n_pt_doc_id))
            )
        )

    def _l10n_pt_print_as_proforma(self):
        self.ensure_one()
        return (
            self.state == "posted"
            and self.move_type == "out_invoice"
            and self.journal_id.country_code == "PT"
            and not self._l10n_pt_uses_provider_pdf()
        )

    def _l10n_pt_issued_invoice_row(self):
        self.ensure_one()
        if not self.l10n_pt_doc_id:
            return self.env["l10n_pt.fiscal.document"]
        rows = self._l10n_pt_fiscal_documents(
            remote_id=str(self.l10n_pt_doc_id), order="id desc"
        )
        return rows.filtered(lambda row: row.document_kind == "invoice")[:1]

    def _l10n_pt_report_pdf_attachment(self):
        self.ensure_one()
        # Stricter than the mixin default: a posted provider invoice
        # serves its stored PDF even when registry issuance left no
        # done document row.
        if not self._l10n_pt_uses_provider_pdf():
            return None
        if attachment := self.invoice_pdf_report_id:
            return attachment
        # Annulled documents lose the field slot on cancel; the
        # refreshed PDF lives on the fiscal document registry row.
        return self._l10n_pt_issued_invoice_row().pdf_attachment_id or None

    def _l10n_pt_stored_document_pdf(self):
        """Return the stored provider PDF; never calls the provider API.

        Issuance (Confirm) fetches the PDF best-effort and Print fetches
        on demand; every other consumer only reads what is stored.
        """
        self.ensure_one()
        self._l10n_pt_check_document_issued()
        if attachment := self.invoice_pdf_report_id:
            return attachment
        if attachment := self._l10n_pt_report_pdf_attachment():
            return attachment
        raise exceptions.UserError(
            self.env._(
                "The legal document PDF has not been retrieved yet. "
                "Print the document to fetch it, then try again."
            )
        )

    def _l10n_pt_ensure_document_pdf(self):
        self.ensure_one()
        self._l10n_pt_check_document_issued()
        if attachment := self.invoice_pdf_report_id:
            self._l10n_pt_set_main_attachment(attachment)
            return attachment
        if attachment := self._l10n_pt_report_pdf_attachment():
            # Annulled documents keep their refreshed PDF on the
            # fiscal document registry row instead of the field slot.
            self._l10n_pt_set_main_attachment(attachment)
            return attachment
        content = self._l10n_pt_fetch_document_pdf(remote_id=self.l10n_pt_doc_id)
        name = "%s.pdf" % (self.l10n_pt_doc_number or self.l10n_pt_doc_id)
        document = self._l10n_pt_issued_invoice_row()
        if self.state == "cancel":
            # Mirror _l10n_pt_refresh_fiscal_document_pdf: the annulled
            # copy is a plain attachment linked to the registry row — never
            # the detached field slot — so the chatter preview keeps
            # showing it.
            if document:
                attachment = document.with_env(self.env)._create_pdf_attachment(
                    name, content, owner=self
                )
            else:
                attachment = self._l10n_pt_create_pdf_attachment(name, content)
            self._l10n_pt_set_main_attachment(attachment)
            return attachment
        if document:
            attachment = document.with_env(self.env)._create_pdf_attachment(
                name, content, owner=self, res_field="invoice_pdf_report_file"
            )
        else:
            attachment = self._l10n_pt_create_pdf_attachment(
                name, content, res_field="invoice_pdf_report_file"
            )
        self.invalidate_recordset(["invoice_pdf_report_id", "invoice_pdf_report_file"])
        self._l10n_pt_set_main_attachment(attachment)
        return attachment

    def _get_invoice_legal_documents(self, filetype, allow_fallback=False):
        if filetype == "pdf" and self._l10n_pt_uses_provider_pdf():
            if self.state == "cancel":
                # The issued-version PDF was detached on cancel; fetch
                # the annulled copy on demand and serve it directly.
                attachment = self._l10n_pt_ensure_document_pdf()
                return [
                    {
                        "filename": attachment.name,
                        "filetype": attachment.mimetype,
                        "content": attachment.raw,
                    }
                ]
            self._l10n_pt_stored_document_pdf()
        return super()._get_invoice_legal_documents(
            filetype, allow_fallback=allow_fallback
        )

    def _get_invoice_legal_documents_all(self, allow_fallback=False):
        if self.state == "cancel" and self._l10n_pt_uses_provider_pdf():
            return self._get_invoice_legal_documents(
                "pdf", allow_fallback=allow_fallback
            )
        if self._l10n_pt_uses_provider_pdf():
            self._l10n_pt_stored_document_pdf()
        return super()._get_invoice_legal_documents_all(allow_fallback=allow_fallback)

    def _l10n_pt_transport_mentions(self):
        """Transport mentions block with the values resolvable today.

        Document content for the Portuguese tax authority, so the
        wording is fixed Portuguese rather than a translated UI term.
        Values are best-effort defaults at injection time — the user
        reviews and completes them in the observations text. The
        loading place is the invoice's Transport Loading Address, or
        the company address when empty; the unloading place is the
        delivery address, or the customer's; the transport date and
        time defaults to now, in the user's timezone — review it
        before posting when the goods leave later.
        """
        self.ensure_one()
        loading = self.l10n_pt_doc_loading_partner_id or self.company_id.partner_id
        unloading = self.partner_shipping_id or self.partner_id
        load_addr = loading._display_address(without_name=True, separator=", ")
        unload_addr = unloading._display_address(without_name=True, separator=", ")
        transports = format_datetime(self.env, fields.Datetime.now())
        # Markup.format escapes the interpolated values itself —
        # the safe way to build HTML, unlike f-strings where every
        # interpolation is unescaped by default.
        return Markup(
            "<p>Local de Carga: {}</p>"
            "<p>Local de Descarga: {}</p>"
            "<p>Data e Hora de Transporte: {}</p>"
        ).format(load_addr, unload_addr, transports)

    def _l10n_pt_inject_transport_mentions(self):
        """Prepend the transport mentions to the observations.

        One-shot template for newly enabled invoices: users review and
        complete the values inline afterwards, and editing or deleting
        the mentions is respected — the injection only runs when the
        switch turns on, and never twice for the same observations.
        """
        for move in self:
            if (
                move.move_type != "out_invoice"
                or not move.l10n_pt_doc_is_valid_transport
                or "Local de Carga" in (move.narration or "")
            ):
                continue
            move.narration = move._l10n_pt_transport_mentions() + (move.narration or "")

    def _l10n_pt_account_series_family(self, doc_type):
        """Series family governing this document's numbering.

        A rectificativo of an issued document keeps the original's
        recorded family — even after the journal family changed;
        other documents (and corrections of unissued originals) use
        the journal's current family.
        """
        self.ensure_one()
        if doc_type == "NC":
            origin = self.reversed_entry_id
        elif doc_type == "ND" and "debit_origin_id" in self._fields:
            origin = self.debit_origin_id
        else:
            origin = self.browse()
        if origin.l10n_pt_doc_id:
            return origin.l10n_pt_doc_series_id.family_id
        return self.journal_id.l10n_pt_doc_series_family_id

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        # Snapshot the journal defaults after super(): core resolves the
        # default journal during create, so journal_id is only final here.
        for move, vals in zip(moves, vals_list, strict=True):
            if not move.is_sale_document():
                continue
            context = self.env.context
            # Forms serialize empty provider fields, so only truthy values count
            # as explicit overrides; falsy entries still take the journal default.
            journal_provider = move.journal_id.l10n_pt_doc_provider_id
            if (
                not vals.get("l10n_pt_doc_provider_id")
                and "default_l10n_pt_doc_provider_id" not in context
                and move.l10n_pt_doc_provider_id != journal_provider
            ):
                move.l10n_pt_doc_provider_id = journal_provider
            if (
                not vals.get("l10n_pt_doc_type")
                and "default_l10n_pt_doc_type" not in context
                and (provider := move._l10n_pt_provider()) is not None
            ):
                doc_type = provider._get_document_type(move)
                if move.l10n_pt_doc_type != doc_type:
                    move.l10n_pt_doc_type = doc_type
            # The journal's series pin prefills the picker; posting still
            # requires the field to be filled, so an unpinned journal
            # leaves the choice to the user.
            if (
                not vals.get("l10n_pt_doc_series_id")
                and move.l10n_pt_doc_series_enabled
                and move.journal_id
                and (
                    series := move.journal_id._l10n_pt_doc_series(move.l10n_pt_doc_type)
                )
                and series.provider_id == move.l10n_pt_doc_provider_id
            ):
                move.l10n_pt_doc_series_id = series
        # The default applies indiscriminately, but only customer
        # invoices may double as transport documents: strip the switch
        # from everything else in one batched write.
        non_invoices = moves.filtered(
            lambda m: m.move_type != "out_invoice" and m.l10n_pt_doc_is_valid_transport
        )
        if non_invoices:
            non_invoices.write({"l10n_pt_doc_is_valid_transport": False})
        moves._l10n_pt_inject_transport_mentions()
        return moves

    def action_l10n_pt_cancel(self):
        # Issued documents annul remotely with a user-provided reason;
        # the wizard collects it and forwards it through the context.
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Cancel"),
            "res_model": "l10n_pt.move.cancel",
            "view_mode": "form",
            "target": "new",
            "context": {"default_move_ids": [Command.set(self.ids)]},
        }

    def _l10n_pt_record_issued_invoice(
        self,
        provider,
        provider_account,
        doc_type,
        remote_id,
        number,
        *,
        preview_url=None,
        external_reference=None,
    ):
        """Record the provider-issued document against this invoice."""
        vals = self._prepare_fiscal_doc_values(
            provider,
            provider_account,
            doc_type,
            remote_id,
            number,
            document_kind="invoice",
            preview_url=preview_url,
        )
        vals.update(
            date=self.invoice_date or self.date,
            amount_total=self.amount_total,
            external_reference=external_reference,
        )
        self.env["l10n_pt.fiscal.provider"]._check_issued_document_values(self, vals)
        return self.env["l10n_pt.fiscal.document"].create_fiscal_doc(vals, source=self)

    def _l10n_pt_fiscal_series_source(self):
        return self.journal_id

    def _l10n_pt_fiscal_document_button_domain(self):
        # Receipts are issued by payments, not by the invoice; a
        # payment settling several invoices links its receipt document
        # to each of them through the smart button.
        registry = self.env["l10n_pt.fiscal.document"]
        return (
            super()._l10n_pt_fiscal_document_button_domain()
            | registry._source_domain(self.reconciled_payment_ids)
        )

    def button_cancel(self):
        # Void the remote legal document before cancelling locally; a
        # cancelled move can never be reconfirmed, so the provider call
        # must succeed first or nothing changes. Providers are all resolved
        # upfront so a missing adapter cannot leave earlier documents voided
        # while a later one blocks the batch; a provider failure mid-loop is
        # covered by requiring _cancel_fiscal_document to be idempotent.
        if self.filtered(lambda move: move.state == "cancel"):
            # Core rejects the whole batch on already-cancelled moves; fail
            # before any remote call for the same reason.
            raise exceptions.UserError(
                self.env._("Only draft journal entries can be cancelled.")
            )
        # Core flips payments whose journal entry is this move to
        # ``canceled`` without running their own cancel flow — payments
        # with fiscal documents must be cancelled explicitly so the
        # provider void runs. Payments already ``canceled`` are
        # excluded: ``action_cancel`` cancels the entry move itself.
        payments = self.payment_ids.filtered(lambda p: p.state != "canceled")
        if payments._l10n_pt_fiscal_documents(state="done"):
            raise exceptions.UserError(
                self.env._(
                    "This entry is the journal entry of payments with "
                    "fiscal documents. Cancel the payments explicitly "
                    "so their fiscal documents are voided."
                )
            )
        providers = []
        for doc in self.filtered("l10n_pt_doc_id"):
            provider = doc._l10n_pt_registry_provider(
                remote_id=doc.l10n_pt_doc_id, fallback=True
            )
            if provider is None:
                # An issued document always had a provider; if it cannot be
                # resolved now, voiding remotely is impossible — block rather
                # than orphan the remote document with a local cancel.
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s for %(doc)s is "
                        "not installed. Reinstall it to cancel the document.",
                        code=doc._l10n_pt_registry_code(remote_id=doc.l10n_pt_doc_id)
                        or doc.l10n_pt_doc_provider_id.code
                        or "?",
                        doc=doc.display_name,
                    )
                )
            providers.append((doc, provider))
        for doc, provider in providers:
            provider._cancel_fiscal_document(doc)
            doc._l10n_pt_store_cancel_audit()
        # Core resets posted moves to draft inside button_cancel; allow that
        # internal transition for issued documents via a context flag.
        result = super(
            AccountMove, self.with_context(l10n_pt_doc_cancel=True)
        ).button_cancel()
        for doc, _provider in providers:
            # The provider regenerates the document PDF on annulment;
            # refresh runs after the local cancel because core detaches
            # invoice_pdf_report_file on the way — the refresh rewrites
            # the slot so the cancelled invoice keeps the annulled copy.
            doc._l10n_pt_refresh_fiscal_document_pdf()
        return result

    def write(self, vals):
        # Issued documents and linked fiscal documents both block a
        # draft reset — corrections go through credit notes. Guarding
        # write() covers button_draft and any direct state write;
        # button_cancel sets the ``l10n_pt_doc_cancel`` context flag
        # for its internal reset.
        if (
            vals.get("state") == "draft"
            and not self.env.context.get("l10n_pt_doc_cancel")
            and (self.filtered("l10n_pt_doc_id") or self._l10n_pt_fiscal_documents())
        ):
            raise exceptions.UserError(
                self.env._("Moves with a fiscal document cannot be reset to draft.")
            )
        # The issued series is part of the legal document identity:
        # rewriting it over RPC would desynchronize Odoo from the
        # provider's numbering. Storing the pick at issuance is fine —
        # the record is not issued yet at that point.
        if "l10n_pt_doc_series_id" in vals and any(
            move.l10n_pt_doc_series_id.id != vals["l10n_pt_doc_series_id"]
            for move in self.filtered("l10n_pt_doc_id")
        ):
            raise exceptions.UserError(
                self.env._("You cannot change the series of an issued fiscal document.")
            )
        res = super().write(vals)
        if {
            "l10n_pt_doc_series_id",
            "l10n_pt_doc_provider_id",
            "l10n_pt_doc_type",
        } & vals.keys():
            self._l10n_pt_sync_doc_type()
        if vals.get("l10n_pt_doc_is_valid_transport"):
            self._l10n_pt_inject_transport_mentions()
        return res

    def _l10n_pt_sync_doc_type(self):
        """Refresh the stored document type after a series or provider change.

        ``l10n_pt_doc_type`` is derived, not editable: a typed series
        pick decides it (an FR series turns the invoice into an
        invoice-receipt) and clearing the pick falls back to the
        provider's move-type mapping. Only unissued drafts may change.
        """
        for move in self.filtered(
            lambda m: (
                m.state == "draft" and not m.l10n_pt_doc_id and m.is_sale_document()
            )
        ):
            provider = move._l10n_pt_provider()
            doc_type = provider._get_document_type(move) if provider else False
            if move.l10n_pt_doc_type != doc_type:
                move.l10n_pt_doc_type = doc_type

    # Sources with fiscal documents are part of the audit trail and
    # cannot be deleted; refusing here is the point of the override.
    # pylint: disable=no-raise-unlink
    def unlink(self):
        # Moves with fiscal documents are part of the audit trail:
        # they cannot be deleted.
        if self._l10n_pt_fiscal_documents():
            raise exceptions.UserError(
                self.env._("Moves with a fiscal document cannot be deleted.")
            )
        return super().unlink()

    def _post(self, soft=True):
        # The stored provider must match the journal's when a move is actually
        # posted, before any provider request; soft posting only checks moves
        # that are due, not future-dated ones queued for later.
        today = fields.Date.context_today(self) if soft else None
        for move in self:
            if not (
                move.state == "draft"
                and move.is_sale_document()
                and (not soft or not move.date or move.date <= today)
            ):
                continue
            if (
                move.journal_id.country_code == "PT"
                and move.l10n_pt_doc_provider_id
                != move.journal_id.l10n_pt_doc_provider_id
            ):
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider on %(invoice)s does not match "
                        "the provider configured on journal %(journal)s.",
                        invoice=move.display_name,
                        journal=move.journal_id.display_name,
                    )
                )
            if (
                move.l10n_pt_doc_provider_id
                and not move.l10n_pt_doc_id
                and move._l10n_pt_provider() is None
            ):
                raise exceptions.UserError(
                    self.env._(
                        "The legal document provider %(code)s is not installed.",
                        code=move.l10n_pt_doc_provider_id.code,
                    )
                )
            if (
                move.l10n_pt_doc_enabled
                and not move.l10n_pt_doc_id
                and not move.l10n_pt_doc_type
            ):
                # l10n_pt_create_document would fail after posting; catch it
                # here so no remote document is issued for a doomed batch.
                raise exceptions.UserError(
                    self.env._(
                        "Document %(doc)s is missing the legal document type!",
                        doc=move.display_name,
                    )
                )
            if (
                move.l10n_pt_doc_enabled
                and not move.l10n_pt_doc_id
                and not move.l10n_pt_doc_series_id
                and (series_provider := move._l10n_pt_provider()) is not None
                and series_provider._requires_document_series(move)
            ):
                # Providers with mandatory series require an explicit
                # pick; the journal pin only prefills the draft
                # default. Optional-series providers (their account
                # applies a default series) are not blocked here.
                raise exceptions.UserError(
                    self.env._(
                        "Document %(doc)s requires a Document Series to be "
                        "issued through %(provider)s; select one before "
                        "confirming.",
                        doc=move.display_name,
                        provider=(
                            move.l10n_pt_doc_provider_id
                            or move.journal_id.l10n_pt_doc_provider_id
                        ).name,
                    )
                )
            # A rectificativo keeps its issued original's family: when
            # the journal moved to another provider — or the document's
            # provider was cleared — the family check must fail here,
            # before anything is asked to issue on a family it does not
            # own and before the move posts locally without a legal
            # document.
            family = move._l10n_pt_account_series_family(move.l10n_pt_doc_type)
            if (
                not move.l10n_pt_doc_id
                and family
                and (
                    family.provider_id != move.l10n_pt_doc_provider_id
                    or family.company_id != move.company_id
                )
            ):
                raise exceptions.UserError(
                    self.env._(
                        "The series family %(family)s of %(doc)s does "
                        "not belong to this document's provider and "
                        "company.",
                        family=family.display_name,
                        doc=move.display_name,
                    )
                )
            provider = move._l10n_pt_provider()
            if (
                move.l10n_pt_doc_enabled
                and not move.l10n_pt_doc_id
                and provider is not None
            ):
                provider._check_document_before_issue(move)
        res = super()._post(soft=soft)
        # Only the records actually posted get a legal document:
        # scheduled invoices are skipped until they post for real.
        for doc in res:
            if doc.l10n_pt_doc_enabled and not doc.l10n_pt_doc_id:
                doc.l10n_pt_create_document()
                doc._l10n_pt_sync_document_pdf()
                if doc.l10n_pt_doc_number and not doc.inalterable_hash:
                    # The legal document number becomes the move's
                    # number; hash-chained moves keep the name they
                    # were hashed with. Posted names are unique per
                    # journal, so a clash leaves the sequence name.
                    clash = doc.search_count(
                        [
                            ("name", "=", doc.l10n_pt_doc_number),
                            ("journal_id", "=", doc.journal_id.id),
                            ("state", "=", "posted"),
                            ("id", "!=", doc.id),
                        ]
                    )
                    if clash:
                        _logger.info(
                            "Legal number %s of %s already used in %s; "
                            "keeping sequence name",
                            doc.l10n_pt_doc_number,
                            doc.name,
                            doc.journal_id.name,
                        )
                    else:
                        try:
                            doc.name = doc.l10n_pt_doc_number
                        except exceptions.UserError as error:
                            _logger.info(
                                "Legal number not applied to %s name: %s",
                                doc.name,
                                error,
                            )
        return res

    def _get_last_sequence_domain(self, relaxed=False):
        # Issued fiscal documents carry the provider's legal number as
        # ``name``; they must not feed the journal sequence computation.
        condition = super()._get_last_sequence_domain(relaxed=relaxed)
        return SQL("%s AND l10n_pt_doc_id IS NULL", condition)

    def _l10n_pt_sync_document_pdf(self):
        self.ensure_one()
        provider = self._l10n_pt_provider()
        if provider is not None and provider.invoice_policy == "manual":
            # Manual PDF policy: never fetch at posting; the certified
            # copy is retrieved on print demand or explicit retry.
            return
        self._l10n_pt_poll_document_pdf()
