# Sandbox issuance tests

**Status:** Implemented and verified against the InvoiceXpress sandbox
**Date:** 2026-12-27

## Contract

- Keep real document issuance out of the standard suite and separate from
  read-only live checks. Require both an explicit test tag and sandbox credentials.
- The shared workflow checks that the provider is in Test mode, issues through
  the source's normal workflow, verifies the registry identity and provider PDF,
  and attempts cancellation even if a post-issuance assertion fails.
- InvoiceXpress checks the invoice and its payment receipt in one flow, then
  cancels the receipt before the invoice.
- Sales issues and cancels a pro forma without canceling the sales order.
  The registry row, not the order, carries the remote document identity.
- Stock validates a delivery, verifies its transport guide, and cancels the
  guide without reversing the delivery. Both bridges verify the real provider
  PDF and independently read back the remote number and cancellation state.
- When Stock follows another sandbox case in the same run, wait until one
  minute has elapsed since that case finished. A Stock-only run does not wait.
- Each adapter sets up its own sandbox account and verifies the remote state
  after issuance and cancellation. InvoiceXpress uses the sandbox account's
  default series unless a registered test series is explicitly selected.
  Never fall back to production credentials.
- Run only on a dedicated sandbox and disposable Odoo database. Transaction
  rollback does not remove remote records, and a failure before Odoo receives the
  remote ID can leave a document requiring manual cleanup.
