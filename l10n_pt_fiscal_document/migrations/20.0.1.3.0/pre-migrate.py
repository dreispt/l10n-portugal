# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.tools.sql import create_column


def migrate(cr, version):
    create_column(cr, "l10n_pt_fiscal_document", "source_model", "varchar")
    create_column(cr, "l10n_pt_fiscal_document", "source_id", "int4")
    cr.execute(
        """
        UPDATE l10n_pt_fiscal_document
           SET source_model = split_part(related_ref, ',', 1),
               source_id = split_part(related_ref, ',', 2)::integer
         WHERE related_ref IS NOT NULL
        """
    )
