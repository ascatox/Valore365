"""Currency codes: provider strings, minor units and the FX series to use.

Some listings are quoted in the minor unit of a currency: London in pence
(Yahoo reports ``GBp`` / ``GBX``), Tel Aviv in agorot (``ILA``),
Johannesburg in cents (``ZAc``). Their prices are stored as delivered (minor
units) under a 3-letter code (``GBX``, ``ILA``, ``ZAC``) and converted with
the FX series of the major currency times the factor (0.01): 9000 GBX is
90 GBP.

Pure functions, no DB access: the repository (``repository/_fx.py``) and
the market data code share them so every path maps the codes the same way.
"""

from __future__ import annotations

# Minor-unit code -> (major currency whose FX series converts it, factor).
MINOR_UNITS: dict[str, tuple[str, float]] = {
    "GBX": ("GBP", 0.01),
    "ILA": ("ILS", 0.01),
    "ZAC": ("ZAR", 0.01),
}

# Provider spellings of the minor units, matched case-sensitively before the
# generic upper-casing: 'GBp' is pence while 'GBP' is pounds.
_PROVIDER_MINOR_ALIASES: dict[str, str] = {
    "GBp": "GBX",
    "GBX": "GBX",
    "GBx": "GBX",
    "ILA": "ILA",
    "ILa": "ILA",
    "ZAc": "ZAC",
    "ZAC": "ZAC",
}


def normalize_provider_currency(raw: str | None) -> str | None:
    """Provider currency string -> stored 3-letter uppercase code.

    Minor units first (case-sensitive): 'GBp' / 'GBX' / 'GBx' -> 'GBX',
    'ILA' / 'ILa' -> 'ILA', 'ZAc' / 'ZAC' -> 'ZAC'. Otherwise the stripped,
    upper-cased string when it is exactly 3 ASCII letters ('usd' -> 'USD',
    'GBP' stays 'GBP'), else None (empty, numeric, longer codes...).
    """
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    alias = _PROVIDER_MINOR_ALIASES.get(value)
    if alias is not None:
        return alias
    if len(value) == 3 and value.isascii() and value.isalpha():
        return value.upper()
    return None


def fx_source(currency: str) -> tuple[str, float]:
    """(currency whose FX series converts ``currency``, factor), uppercase.

    'GBX' -> ('GBP', 0.01): an amount in pence is amount x 0.01 x the GBP
    rate. Any other code converts with its own series: 'usd' -> ('USD', 1.0).
    """
    code = str(currency or "").strip().upper()
    minor = MINOR_UNITS.get(code)
    if minor is not None:
        return minor
    return code, 1.0


def fx_series_currency(currency: str, base: str) -> str | None:
    """The FX series (from currency) needed to convert ``currency`` into ``base``.

    None when no series is needed: the same currency, or a minor unit of the
    base (GBX into a GBP portfolio is the factor 0.01 alone). 'GBX' into EUR
    needs the 'GBP' series.
    """
    major, _ = fx_source(currency)
    if not major:
        return None
    base_code = str(base or "").strip().upper()
    if major == base_code:
        return None
    return major
