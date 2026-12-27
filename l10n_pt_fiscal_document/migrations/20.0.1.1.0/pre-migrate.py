# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.tools.sql import column_exists, rename_column


def migrate(cr, version):
    table = "l10n_pt_fiscal_document"
    for old, new in (
        ("remote_id", "doc_remote_id"),
        ("referencia_externa", "external_reference"),
    ):
        if column_exists(cr, table, old) and not column_exists(cr, table, new):
            rename_column(cr, table, old, new)
