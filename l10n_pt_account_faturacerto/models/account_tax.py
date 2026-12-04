# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models

# FaturaCerto CodigoIsencao enum (AT table M), minus M25 which the API
# no longer accepts on new documents.
FATURACERTO_EXEMPTION_CODES = [
    ("M01", "Artigo 16.º, n.º 6 do CIVA ou similar"),
    ("M02", "Artigo 6.º do Decreto-Lei n.º 198/90, de 19 de Junho"),
    ("M04", "Artigo 13.º do CIVA ou similar"),
    ("M05", "Artigo 14.º do CIVA ou similar"),
    ("M06", "Artigo 15.º do CIVA ou similar"),
    ("M07", "Artigo 9.º do CIVA ou similar"),
    ("M09", "IVA - não confere direito a dedução"),
    ("M10", "IVA - Regime de isenção"),
    ("M11", "Regime particular do tabaco"),
    ("M12", "Regime da margem de lucro - Agências de viagens"),
    ("M13", "Regime da margem de lucro - Bens em segunda mão"),
    ("M14", "Regime da margem de lucro - Objetos de arte"),
    ("M16", "Artigo 14.º do RITI ou similar"),
    ("M19", "Outras isenções"),
    ("M20", "IVA - regime forfetário"),
    ("M21", "IVA – não confere direito à dedução"),
    ("M26", "Motivo de isenção M26"),
    ("M30", "IVA - autoliquidação (2.1.i)"),
    ("M31", "IVA - autoliquidação (2.1.j)"),
    ("M32", "IVA - autoliquidação (2.1.l)"),
    ("M33", "IVA - autoliquidação (2.1.m)"),
    ("M34", "IVA - autoliquidação (2.1.n)"),
    ("M35", "IVA - autoliquidação (2.1.j)"),
    ("M40", "IVA - autoliquidação (6.6.a)"),
    ("M41", "IVA - autoliquidação (8.3.R)"),
    ("M42", "IVA - autoliquidação (21.2007)"),
    ("M43", "IVA - autoliquidação (362.99)"),
    ("M44", "IVA - Regras especificas - artigo 6.°"),
    ("M45", "IVA - regime transfronteiriço de isenção"),
    ("M46", "IVA - e-TaxFree"),
    ("M99", "Não sujeito; não tributado ou similar"),
]


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_pt_faturacerto_exemption_code = fields.Selection(
        FATURACERTO_EXEMPTION_CODES,
        string="FaturaCerto VAT Exemption Code",
        help="Exemption code sent to FaturaCerto for lines using this "
        "zero-percent sales tax.",
    )
