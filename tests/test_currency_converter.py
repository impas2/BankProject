from decimal import Decimal

import pytest

from models.common.currency import Currency
from models.common.currency_converter import CurrencyConverter


def test_eur_kzt_rates_are_consistent_in_both_directions() -> None:
    converter = CurrencyConverter()

    tenge = converter.convert(Decimal("100"), Currency.EUR, Currency.KZT)

    assert tenge == Decimal("62500.00")
    assert converter.convert(tenge, Currency.KZT, Currency.EUR) == Decimal("100.00")


@pytest.mark.parametrize(
    ("amount", "source_currency", "target_currency", "expected"),
    [
        pytest.param("1.234", Currency.USD, Currency.USD, "1.234", id="same-currency"),
        pytest.param("0.49", Currency.RUB, Currency.USD, "0.00", id="below-half-cent"),
        pytest.param(
            "0.50", Currency.RUB, Currency.USD, "0.01", id="half-cent-rounds-up"
        ),
    ],
)
def test_conversion_precision(
    amount: str, source_currency: Currency, target_currency: Currency, expected: str
) -> None:
    converted = CurrencyConverter().convert(
        Decimal(amount), source_currency, target_currency
    )

    assert converted == Decimal(expected)
