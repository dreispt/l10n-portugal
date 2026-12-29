# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.tools.sql import column_exists, create_column


def migrate(cr, version):
    table = "l10n_pt_fiscal_document"
    for column, column_type in (("source_model", "varchar"), ("source_id", "int4")):
        if not column_exists(cr, table, column):
            create_column(cr, table, column, column_type)
    if not column_exists(cr, table, "related_ref"):
        return

    # Only complete partial links that agree with the legacy reference.
    cr.execute(
        """
        UPDATE l10n_pt_fiscal_document
           SET source_model = split_part(related_ref, ',', 1),
               source_id = split_part(related_ref, ',', 2)::integer
         WHERE related_ref IS NOT NULL
           AND (source_model IS NULL OR source_id IS NULL)
           AND (source_model IS NULL OR source_model = split_part(related_ref, ',', 1))
           AND (source_id IS NULL OR source_id = split_part(related_ref, ',', 2)::integer)
        """
    )
