from decimal import Decimal

from models.common.currency import Currency


class CurrencyExchange:
    def __init__(self) -> None:
        # Учебные курсы: сколько единиц каждой валюты дают за 1 USD.
        units_per_usd = {
            Currency.USD: Decimal("1"),
            Currency.EUR: Decimal("0.8"),
            Currency.RUB: Decimal("100"),
            Currency.KZT: Decimal("500"),
            Currency.CNY: Decimal("8"),
        }
        self.rates = {
            (source, target): target_units / source_units
            for source, source_units in units_per_usd.items()
            for target, target_units in units_per_usd.items()
            if source != target
        }

    def get_rate(self, from_currency: Currency, to_currency: Currency) -> Decimal:
        return self.rates[(from_currency, to_currency)]
