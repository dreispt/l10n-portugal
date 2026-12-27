# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.tools.sql import column_exists, drop_not_null


def migrate(cr, version):
    table = "l10n_pt_fiscal_document"
    if column_exists(cr, table, "provider_account_id"):
        # Copy the authoritative historical identity, not current settings.
        cr.execute(
            """
            UPDATE l10n_pt_fiscal_document AS document
               SET provider = account.provider_code,
                   provider_account = account.external_account
              FROM l10n_pt_fiscal_provider_account AS account
             WHERE document.provider_account_id = account.id
            """
        )
        drop_not_null(cr, table, "provider_account_id")
    cr.execute(
        """
        UPDATE l10n_pt_fiscal_document
           SET provider_account = '-'
         WHERE provider_account IS NULL OR provider_account = ''
        """
    )
    cr.execute(
        """
        SELECT id FROM l10n_pt_fiscal_document
         WHERE provider IS NULL OR provider = ''
         LIMIT 1
        """
    )
    if row := cr.fetchone():
        raise ValueError(f"Missing historical fiscal provider for document {row[0]}")
