# Copyright 2025 ecki
# SPDX-License-Identifier: Apache-2.0

import json
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

import pytest

from splitp2p import currency
from splitp2p.storage import Store


@pytest.mark.parametrize(
    "text, code, expected",
    [
        ("12.5", "EUR", 1250),
        (" 12,50 ", "EUR", 1250),
        ("0", "EUR", 0),
        ("007", "JPY", 7),
        ("1.234", "KWD", 1234),
        ("0.0001", "CLF", 1),
        ("0.1", "EUR", 10),
        ("1234567890.99", "EUR", 123456789099),
    ],
)
def test_parse_amount(text, code, expected):
    assert currency.parse_amount(text, code) == expected


@pytest.mark.parametrize(
    "text, code",
    [
        ("", "EUR"),
        ("1.234", "EUR"),
        ("1.5", "JPY"),
        ("1.000,00", "EUR"),
        ("1 000", "EUR"),
        ("-1", "EUR"),
        ("+1", "EUR"),
        ("1.", "EUR"),
        (".5", "EUR"),
        ("1e3", "EUR"),
        ("²", "EUR"),
        ("\u0661", "EUR"),
        ("nan", "EUR"),
    ],
)
def test_parse_amount_refuses(text, code):
    with pytest.raises(ValueError):
        currency.parse_amount(text, code)


def test_format_amount():
    assert currency.format_amount(1250, "EUR") == "12.50"
    assert currency.format_amount(-5, "EUR") == "-0.05"
    assert currency.format_amount(1250, "JPY") == "1250"
    assert currency.format_amount(-1250, "KWD") == "-1.250"
    assert "1250" in currency.format_amount(1250, "XYZ")


def test_decimals_table():
    assert len(currency.DECIMALS) == sum(len(c.split()) for c in currency._CODES.values())
    assert [currency.DECIMALS[c] for c in ("JPY", "EUR", "KWD", "CLF")] == [0, 2, 3, 4]
    assert "BGN" not in currency.DECIMALS
    assert set(currency.CURRENCIES) == set(currency.DECIMALS)


def test_conversion_is_exact_and_rounds_half_up():
    assert currency.convert(1000, "USD", "EUR", "0.9") == 900
    assert currency.convert(1, "USD", "EUR", "0.5") == 1
    assert currency.convert(1000, "JPY", "EUR", "0.0061") == 610
    assert currency.convert(610, "EUR", "JPY", "163.93") == 1000
    assert currency.convert(1000, "KWD", "EUR", "3") == 300


def test_rates_keep_their_precision():
    assert currency.exchange_rate("USD", "EUR", {"USD": "1.25"}) == "0.8"
    assert currency.exchange_rate("EUR", "EUR", {}) == "1"
    assert currency.exchange_rate("USD", "EUR", {}) is None
    small = currency.exchange_rate("VND", "EUR", {"VND": "30123.45"})
    assert small
    assert abs(Decimal(small) * Decimal("30123.45") - 1) < Decimal("1e-8")
    from splitp2p.records import is_rate

    for rate in ("1.25", "30123.45", "0.00001", "89500"):
        result = currency.exchange_rate("USD", "EUR", {"USD": rate})
        assert result
        assert is_rate(result), result


def test_parse_rate():
    assert currency.parse_rate(" 1,2500 ") == "1.25"
    assert currency.parse_rate("100") == "100"
    for bad in ("", "0", "0.0", "-1", "1e5", "abc"):
        with pytest.raises(ValueError):
            currency.parse_rate(bad)


def _answer(payload):
    return patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(payload).encode()))


def test_rates_are_fetched_only_when_old():
    store = Store()
    with _answer({"rates": {"USD": 1.1, "XXX": 3, "JPY": 0}}):
        assert currency.load_rates(store, "EUR") == ({"USD": "1.1"}, True)
    with patch("urllib.request.urlopen", side_effect=AssertionError("not needed")):
        assert currency.load_rates(store, "EUR") == ({"USD": "1.1"}, True)
    fetched_at = store.rates("EUR")[1]
    assert fetched_at
    later = fetched_at + currency.MAX_AGE
    with patch("time.time", return_value=later), _answer({"rates": {"USD": 1.2}}):
        assert currency.load_rates(store, "EUR")[0] == {"USD": "1.2"}


@pytest.mark.parametrize("payload", [{}, [], {"rates": []}, {"rates": {"USD": "x"}}])
def test_old_rates_stay_if_the_answer_is_useless(payload):
    store = Store()
    store.save_rates("EUR", {"USD": "1.1"}, 0)
    with _answer(payload):
        assert currency.load_rates(store, "EUR") == ({"USD": "1.1"}, False)
    with patch("urllib.request.urlopen", side_effect=OSError):
        assert currency.load_rates(store, "EUR", force=True) == ({"USD": "1.1"}, False)


def test_age_text():
    assert currency.age_text(None) == "never updated"
    with patch("time.time", return_value=10_000):
        assert currency.age_text(9_990) == "just now"
        assert currency.age_text(9_000) == "16m ago"
        assert currency.age_text(0) == "2h 46m ago"
