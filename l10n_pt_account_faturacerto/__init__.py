# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from . import models
from . import wizard


def post_init_hook(env):
    env["l10n_pt.invoice.provider.record"]._register_provider("faturacerto")
