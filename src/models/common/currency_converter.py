from models.common import currency_exchange
from models.common.currency import Currency
from decimal import Decimal, ROUND_HALF_UP

from models.common.currency_errors import CurrencyNotFoundError


class CurrencyConverter:

    def __init__(self):
        self.exchanger = currency_exchange.CurrencyExchange()

    def convert(self, amount: Decimal, from_currency: Currency,
                to_currency: Currency) -> Decimal:
        if from_currency == to_currency:
            return amount
        else:
            try:
                rate = self.exchanger.get_rate(from_currency, to_currency)
                return (amount * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            except KeyError:
                raise CurrencyNotFoundError("Currency not found: from_currency: " + str(from_currency) + " to_currency: " + str(to_currency) + "")
