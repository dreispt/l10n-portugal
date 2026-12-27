# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from time import monotonic, sleep

from odoo.tools import config

from odoo.addons.l10n_pt_fiscal_provider.tests.common import FiscalDocumentWorkflow


class InvoiceXpressSandboxWorkflow(FiscalDocumentWorkflow):
    _last_case_finished = None

    def _make_sandbox_provider(self, *, cooldown=0, **options):
        requested_tags = (config["test_tags"] or "").split(",")
        if not any(
            tag.strip().partition(":")[0].partition("/")[0]
            == "invoicexpress_live_sandbox"
            for tag in requested_tags
        ):
            self.skipTest("Select the invoicexpress_live_sandbox tag explicitly.")
        account, key, vat = self._require_live_sandbox(
            "INVOICEXPRESS_SANDBOX_ACCOUNT_NAME",
            "INVOICEXPRESS_SANDBOX_API_KEY",
            "INVOICEXPRESS_SANDBOX_COMPANY_VAT",
        )
        last_finished = InvoiceXpressSandboxWorkflow._last_case_finished
        if cooldown and last_finished is not None:
            remaining = cooldown - (monotonic() - last_finished)
            if remaining > 0:
                sleep(remaining)
        providers = self.env["l10n_pt.fiscal.provider"].sudo()
        provider = providers.create(
            {
                "name": "InvoiceXpress Live Sandbox",
                "code": "invoicexpress",
                "mode": "test",
                "invoicexpress_test_account_name": account,
                "invoicexpress_test_api_key": key,
                "invoicexpress_sync_contact_details": False,
                **options,
            }
        )
        pt = self.env.ref("base.pt")
        self.env.company.write(
            {
                "country_id": pt.id,
                "account_fiscal_country_id": pt.id,
                "vat": vat,
                "invoicexpress_provider_id": provider.id,
            }
        )
        self.addCleanup(self._record_sandbox_case_finished)
        return provider

    @staticmethod
    def _record_sandbox_case_finished():
        InvoiceXpressSandboxWorkflow._last_case_finished = monotonic()

    def _make_sandbox_tax(self):
        country_id = self.env.ref("base.pt").id
        group = self.env["account.tax.group"].create(
            {
                "name": "Sandbox VAT",
                "country_id": country_id,
                "l10n_pt_tax_region": "PT",
            }
        )
        return self.env["account.tax"].create(
            {
                "name": "IVA23",
                "country_id": country_id,
                "tax_group_id": group.id,
                "type_tax_use": "sale",
                "amount": 23,
            }
        )
