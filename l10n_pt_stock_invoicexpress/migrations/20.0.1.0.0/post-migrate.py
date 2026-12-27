# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tools.sql import column_exists

# Stored document types move from the InvoiceXpress/transport
# vocabulary to AT document type codes.
DOC_TYPE_MAP = {
    "transport": "GT",
    "shipping": "GR",
    "devolution": "GD",
}


def migrate(cr, version):
    # Operation types configured for InvoiceXpress get the provider
    # and the AT document type, without replacing an existing setup.
    if column_exists(cr, "stock_picking_type", "invoicexpress_doc_type"):
        for old, new in DOC_TYPE_MAP.items():
            cr.execute(
                """
                UPDATE stock_picking_type AS operation
                   SET l10n_pt_doc_type = %s,
                       l10n_pt_doc_provider_id = company.invoicexpress_provider_id
                  FROM res_company AS company
                 WHERE company.id = operation.company_id
                   AND company.invoicexpress_provider_id IS NOT NULL
                   AND operation.invoicexpress_doc_type = %s
                   AND operation.l10n_pt_doc_provider_id IS NULL
                """,
                (new, old),
            )

    # Issued transport documents keep their remote identity on the
    # framework fields. Databases migrated through the linear 20.0
    # scripts already carry l10n_pt_doc_id/l10n_pt_doc_number; bases
    # coming straight from 19.0 still use the invoicexpress_* columns.
    if column_exists(cr, "stock_picking", "invoicexpress_id"):
        cr.execute(
            """
            UPDATE stock_picking
               SET l10n_pt_doc_id = invoicexpress_id,
                   l10n_pt_doc_number = invoicexpress_number
             WHERE invoicexpress_id IS NOT NULL
               AND l10n_pt_doc_id IS NULL
            """
        )
    if column_exists(cr, "stock_picking", "l10n_pt_doc_type"):
        for old, new in DOC_TYPE_MAP.items():
            # Linear-migrated values stored on l10n_pt_doc_type
            cr.execute(
                "UPDATE stock_picking SET l10n_pt_doc_type = %s "
                "WHERE l10n_pt_doc_type = %s",
                (new, old),
            )
            # 19.0 values still on invoicexpress_doc_type
            if column_exists(cr, "stock_picking", "invoicexpress_doc_type"):
                cr.execute(
                    "UPDATE stock_picking SET l10n_pt_doc_type = %s "
                    "WHERE invoicexpress_doc_type = %s "
                    "AND l10n_pt_doc_type IS NULL",
                    (new, old),
                )
    cr.execute(
        """
        UPDATE stock_picking AS picking
           SET l10n_pt_doc_provider_id = company.invoicexpress_provider_id
          FROM res_company AS company
         WHERE company.id = picking.company_id
           AND company.invoicexpress_provider_id IS NOT NULL
           AND picking.l10n_pt_doc_id IS NOT NULL
           AND picking.l10n_pt_doc_id <> ''
           AND picking.l10n_pt_doc_provider_id IS NULL
        """
    )
    if column_exists(cr, "stock_picking", "license_plate") and column_exists(
        cr, "stock_picking", "l10n_pt_doc_license_plate"
    ):
        cr.execute(
            """
            UPDATE stock_picking
               SET l10n_pt_doc_license_plate = license_plate
             WHERE license_plate IS NOT NULL
               AND l10n_pt_doc_license_plate IS NULL
            """
        )
