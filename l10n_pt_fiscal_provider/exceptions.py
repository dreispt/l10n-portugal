# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import exceptions


class L10nPtPdfDownloadError(exceptions.UserError):
    """The provider PDF could not be retrieved."""


class L10nPtPdfPendingError(L10nPtPdfDownloadError):
    """The provider is still rendering the legal document PDF."""
