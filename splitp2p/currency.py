# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

"""
Currencies, amounts and exchange rates.

Amounts are integers in the smallest unit of their currency (cents). Text is
translated directly into integers and rates are decimal numbers, so no amount
ever passes through a float.

Rates come from open.er-api.com (free, no API key), at most every 12 hours, and
are kept for offline use. An expense stores the rate it was converted with and
is never converted again.
"""

import json
import logging
import re
import time
import urllib.request
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from splitp2p.storage import Store

logger = logging.getLogger(__name__)

# Digits after the decimal point: ISO 4217, list of 2026-09-17, without codes
# that have no minor unit.
#
# NEVER move or remove a code, even if ISO does: stored amounts are integers in
# the smallest unit and would change their value. Only add new codes.
_CODES = {
    0: "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF",
    2: """
        AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BMD BND BOB BOV BRL BSD
        BTN BWP BYN BZD CAD CDF CHE CHF CHW CNY COP COU CRC CUP CVE CZK DKK DOP
        DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GTQ GYD HKD HNL HTG HUF
        IDR ILS INR IRR JMD KES KGS KHR KPW KYD KZT LAK LBP LKR LRD LSL MAD MDL
        MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR
        NZD PAB PEN PGK PHP PKR PLN QAR RON RSD RUB SAR SBD SCR SDG SEK SGD SHP
        SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TOP TRY TTD TWD TZS UAH USD
        USN UYU UZS VED VES WST XAD XCD XCG YER ZAR ZMW ZWG""",
    3: "BHD IQD JOD KWD LYD OMR TND",
    4: "CLF UYW",
}
DECIMALS = {code: digits for digits, codes in _CODES.items() for code in codes.split()}

# Shown first when choosing a currency
_COMMON = [
    "EUR",
    "USD",
    "GBP",
    "CHF",
    "JPY",
    "CNY",
    "CAD",
    "AUD",
    "SEK",
    "NOK",
    "DKK",
    "PLN",
    "CZK",
    "HUF",
    "RON",
    "TRY",
]
CURRENCIES = _COMMON + sorted(DECIMALS.keys() - set(_COMMON))

MAX_AGE = 12 * 3600  # seconds
_API_URL = "https://open.er-api.com/v6/latest/{base}"
# The terms of the free service ask for this link wherever its rates are used
ATTRIBUTION = "Rates By Exchange Rate API"
ATTRIBUTION_URL = "https://www.exchangerate-api.com"
_RATE_DIGITS = 10  # significant digits of a stored rate


# ---------------------------------------------------------------------------
# Amounts
# ---------------------------------------------------------------------------


def parse_amount(text: str, currency: str) -> int:
    """
    Text to the smallest unit. Comma and point are decimal separators;
    thousands separators, signs and surplus digits are refused. ValueError if
    invalid. Zero is allowed, since a person's share may be zero.
    """
    digits = DECIMALS[currency]
    match = re.fullmatch(r"([0-9]+)(?:[.,]([0-9]+))?", text.strip())
    fraction = (match[2] or "") if match else ""
    if not match or len(fraction) > digits or len(match[1]) > 13:
        raise ValueError(f"not an amount in {currency}: {text!r}")
    return int(match[1] + fraction.ljust(digits, "0"))


def format_amount(amount: int, currency: str) -> str:
    """1250 EUR -> "12.50"."""
    digits = DECIMALS.get(currency)
    if digits is None:  # an original currency that a newer version knows
        return f"{amount} (smallest unit)"
    sign, text = "-" if amount < 0 else "", str(abs(amount)).rjust(digits + 1, "0")
    if not digits:
        return sign + text
    return f"{sign}{text[:-digits]}.{text[-digits:]}"


def major(amount: int, currency: str) -> float:
    """For charts only."""
    return amount / 10 ** DECIMALS[currency]


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------


def _plain(value: Decimal) -> str:
    """Without exponent and trailing zeros, at most 20 characters."""
    rounded = Decimal(f"{value:.{_RATE_DIGITS - 1}e}")
    text = f"{rounded:f}"
    text = text[:20]
    return text.rstrip("0").rstrip(".") if "." in text else text


def exchange_rate(source: str, target: str, rates: dict[str, str]) -> str | None:
    """
    How much one unit of `source` is worth in `target`, as a decimal number.
    `rates` must be those of `target`. None if unknown.
    """
    if source == target:
        return "1"
    try:
        return _plain(1 / Decimal(rates[source]))
    except (KeyError, ArithmeticError):
        return None


def parse_rate(text: str) -> str:
    """A rate typed by the user, in the form it is stored. ValueError if invalid."""
    text = text.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,12})?", text) or not Decimal(text):
        raise ValueError(f"not a rate: {text!r}")
    return _plain(Decimal(text))


def convert(amount: int, source: str, target: str, rate: str) -> int:
    """Smallest unit to smallest unit, rounded half up."""
    shift = DECIMALS[target] - DECIMALS[source]
    exact = (Decimal(amount) * Decimal(rate)).scaleb(shift)
    return int(exact.to_integral_value(ROUND_HALF_UP))


# ---------------------------------------------------------------------------
# Exchange rates
# ---------------------------------------------------------------------------


def _fetch(base: str) -> dict[str, str] | None:
    try:
        request = urllib.request.Request(
            _API_URL.format(base=base), headers={"User-Agent": "SplitP2P/1.0"}
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read(), parse_float=Decimal)
        rates = {c: Decimal(r) for c, r in data["rates"].items() if c in DECIMALS}
        return {c: _plain(r) for c, r in rates.items() if r > 0}
    except (OSError, ValueError, KeyError, AttributeError, TypeError, InvalidOperation) as e:
        logger.warning("Exchange rates not available: %s", e)
        return None


def load_rates(store: "Store", base: str, force: bool = False) -> tuple[dict[str, str], bool]:
    """
    Stored rates, or new ones if they are too old. May take some seconds.
    The second value is False if new ones were needed but not available.
    """
    rates, fetched_at = store.rates(base)
    if not force and fetched_at is not None and 0 <= time.time() - fetched_at < MAX_AGE:
        return rates, True
    fresh = _fetch(base)
    if fresh:
        store.save_rates(base, fresh, int(time.time()))
        return fresh, True
    return rates, False


def age_text(fetched_at: int | None) -> str:
    if fetched_at is None:
        return "never updated"
    minutes = max(0, int(time.time()) - fetched_at) // 60
    if minutes < 1:
        return "just now"
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest}m ago"
    return f"{hours}h {rest}m ago" if rest else f"{hours}h ago"
