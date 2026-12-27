# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, exceptions, fields, models


class L10nPtFiscalSeries(models.Model):
    _inherit = "l10n_pt.fiscal.series"

    metadata = fields.Json(
        help="Provider-specific series attributes kept for display "
        "and debugging (year, AT state, recovery flag, ...).",
    )

    def action_sync_from_providers(self):
        """Sync series for every provider configured on this company."""
        # Public RPC entry point (list header button): gate to internal
        # users: the sync writes with sudo() and calls provider APIs.
        if not self.env.user.has_group("base.group_user"):
            raise exceptions.AccessError(
                self.env._("Only internal users can synchronize document series.")
            )
        providers = self._l10n_pt_series_sync_providers()
        if not providers:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("Document series"),
                    "message": self.env._(
                        "No legal document provider is configured on this company."
                    ),
                    "type": "warning",
                },
            }
        written = sum(provider._sync_document_series() or 0 for provider in providers)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Document series"),
                "message": self.env._(
                    "Series synchronized for the configured providers "
                    "(%(count)s records).",
                    count=written,
                ),
                "type": "success",
            },
        }

    def _l10n_pt_series_sync_providers(self):
        """Providers configured by the installed source bridges."""
        return self.env["l10n_pt.fiscal.provider"]

    @api.model
    def _apply_series_snapshot(self, provider, company, snapshot):
        """Apply a complete set of eligible series keyed by remote code."""
        provider.ensure_one()
        company.ensure_one()
        series = self.sudo().with_context(active_test=False)
        existing_by_code = {
            row.remote_code: row
            for row in series.search(
                [
                    ("provider_id", "=", provider.id),
                    ("company_id", "=", company.id),
                ]
            )
        }
        to_create = []
        for remote_code, values in snapshot.items():
            row = existing_by_code.pop(remote_code, None)
            vals = dict(values)
            metadata = dict(vals.get("metadata") or {})
            # This marker describes only rows currently archived by sync.
            metadata.pop("sync_deactivated", None)
            vals["metadata"] = metadata
            if row:
                vals.pop("doc_type", None)
                vals["active"] = row.active or bool(
                    (row.metadata or {}).get("sync_deactivated")
                )
                row.write(vals)
            else:
                to_create.append(
                    dict(
                        vals,
                        provider_id=provider.id,
                        company_id=company.id,
                        remote_code=remote_code,
                        active=True,
                    )
                )
        if to_create:
            series.create(to_create)
        for row in existing_by_code.values():
            if row.active:
                row.write(
                    {
                        "active": False,
                        "metadata": dict(row.metadata or {}, sync_deactivated=True),
                    }
                )
        return len(snapshot)
