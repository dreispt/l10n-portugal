# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import SQL, column_exists

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    if not column_exists(cr, "res_company", "invoicexpress_account_name"):
        # Never had legacy credentials (fresh install of this version).
        return
    Provider = env["l10n_pt.fiscal.provider"].sudo()
    cr.execute(
        """
        SELECT id FROM l10n_pt_fiscal_provider
         WHERE code = 'invoicexpress' ORDER BY id
        """
    )
    available_rows = [r[0] for r in cr.fetchall()]
    cr.execute(
        """
        SELECT id, invoicexpress_account_name, invoicexpress_api_key
          FROM res_company
         ORDER BY id
        """
    )
    companies = []
    for company_id, account_name, api_key in cr.fetchall():
        # The toggle columns were added in 20.0; default to enabled for
        # sources that predate them.
        auto_receipt = sync_contact = True
        if column_exists(cr, "res_company", "invoicexpress_auto_receipt"):
            cr.execute(
                "SELECT invoicexpress_auto_receipt FROM res_company WHERE id = %s",
                (company_id,),
            )
            auto_receipt = cr.fetchone()[0]
        if column_exists(cr, "res_company", "invoicexpress_sync_contact_details"):
            cr.execute(
                "SELECT invoicexpress_sync_contact_details FROM res_company"
                " WHERE id = %s",
                (company_id,),
            )
            sync_contact = cr.fetchone()[0]
        companies.append(
            (company_id, account_name, api_key, auto_receipt, sync_contact)
        )

    for company_id, account_name, api_key, auto_receipt, sync_contact in companies:
        if not account_name or not api_key:
            # No credentials: the company never used InvoiceXpress.
            continue
        # Claim an existing unclaimed row; create one otherwise. New
        # rows take the ORM policy defaults — the pre-feature behaviors,
        # so migration never changes how documents are issued.
        if available_rows:
            row_id = available_rows.pop(0)
            cr.execute(
                """
                UPDATE l10n_pt_fiscal_provider
                   SET invoicexpress_account_name = %s,
                       invoicexpress_api_key = %s,
                       invoicexpress_sync_contact_details = %s,
                       receipt_policy = %s
                 WHERE id = %s
                """,
                (
                    account_name,
                    api_key,
                    sync_contact,
                    "automatic" if auto_receipt else "manual",
                    row_id,
                ),
            )
        else:
            row = Provider.create(
                {
                    "name": "InvoiceXpress",
                    "code": "invoicexpress",
                    "invoicexpress_account_name": account_name,
                    "invoicexpress_api_key": api_key,
                    "invoicexpress_sync_contact_details": sync_contact,
                    "receipt_policy": "automatic" if auto_receipt else "manual",
                }
            )
            row_id = row.id
            _logger.info(
                "Created InvoiceXpress provider row %s for company %s",
                row_id,
                company_id,
            )
        # Link the company and re-point its operational configuration,
        # so remote calls hit this company's account.
        cr.execute(
            "UPDATE res_company SET invoicexpress_provider_id = %s WHERE id = %s",
            (row_id, company_id),
        )
        cr.execute(
            """
            SELECT id FROM l10n_pt_fiscal_provider WHERE code = 'invoicexpress'
            """
        )
        all_rows = tuple(r[0] for r in cr.fetchall()) or (row_id,)
        # Configuration records only: documents keep whatever provider
        # row they reference, since remote calls resolve credentials
        # through the company link, not the document's row.
        for table in (
            "account_journal",
            "stock_picking_type",
        ):
            if not column_exists(cr, table, "l10n_pt_doc_provider_id"):
                continue
            cr.execute(
                SQL(
                    """
                    UPDATE %s
                       SET l10n_pt_doc_provider_id = %s
                     WHERE company_id = %s
                       AND l10n_pt_doc_provider_id IN %s
                       AND l10n_pt_doc_provider_id <> %s
                    """,
                    SQL.identifier(table),
                    row_id,
                    company_id,
                    tuple(all_rows),
                    row_id,
                )
            )

    # The legacy columns are orphaned by the field removal and dropped
    # manually at the database's own pace; values are now safe on the
    # provider rows.
    _logger.info("InvoiceXpress credentials migrated to provider rows")
