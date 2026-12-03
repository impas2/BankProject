from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Optional

from models.audit.audit_event import AuditEventType
from models.audit.audit_log import AuditLog
from models.common.bank_time import to_bank_time
from models.common.currency import Currency
from models.compliance.risk_assessment import RiskAssessment
from models.compliance.risk_rule import RiskRule
from models.operations.transaction import Transaction, TransactionType


def init_currency_transfer_amounts() -> dict[Currency, int]:
    return {
        Currency.USD: 1000,
        Currency.EUR: 100,
        Currency.RUB: 100000,
        Currency.CNY: 10000,
        Currency.KZT: 10000,
    }


def init_rules() -> tuple[RiskRule]:
    rules = list()
    rules.append(RiskRule(2, "Large transfer amount", "LARGE_AMOUNT", False))
    rules.append(RiskRule(2, "Frequent operations", "FREQUENT_OPERATIONS", False))
    rules.append(RiskRule(1, "New recipient", "NEW_RECIPIENT", False))
    rules.append(RiskRule(1, "Night operation", "NIGHT_OPERATION", True))
    return tuple(rules)


class RiskAnalyzer:
    def __init__(self):
        self.rules = init_rules()
        self.currency_transfer_amounts = MappingProxyType(
            init_currency_transfer_amounts()
        )

    def analyze(
        self,
        transaction: Transaction,
        date_time: datetime,
        client_id: Optional[str],
        history: AuditLog,
    ) -> RiskAssessment:
        date_time = to_bank_time(date_time)
        accepted_rules = set()
        if date_time.hour < 5:
            rule: RiskRule = next(
                filter(lambda rule: rule.name == "NIGHT_OPERATION", self.rules)
            )
            accepted_rules.add(rule)
        if (
            self.currency_transfer_amounts[transaction.get_currency]
            <= transaction.get_amount
        ):
            rule: RiskRule = next(
                filter(lambda rule: rule.name == "LARGE_AMOUNT", self.rules)
            )
            accepted_rules.add(rule)
        if self.frequent_operation(date_time, client_id, history):
            rule: RiskRule = next(
                filter(lambda rule: rule.name == "FREQUENT_OPERATIONS", self.rules)
            )
            accepted_rules.add(rule)
        if self.is_a_new_recipient(transaction, date_time, client_id, history):
            rule: RiskRule = next(
                filter(lambda rule: rule.name == "NEW_RECIPIENT", self.rules)
            )
            accepted_rules.add(rule)

        final_score = 0
        final_reasons = set()
        final_blocking = False

        for rule in accepted_rules:
            final_score += rule.score
            final_reasons.add(rule.description)
            if rule.blocking_rule:
                final_blocking = True

        return RiskAssessment(final_score, tuple(final_reasons), final_blocking)

    def frequent_operation(
        self, date_time: datetime, client_id: Optional[str], history: AuditLog
    ) -> bool:

        if client_id is None or client_id == "":
            return False

        date_time = to_bank_time(date_time)
        transactions = history.find(
            client_id=client_id, event_type=AuditEventType.TRANSACTION_STARTED
        )

        transaction_set = set()
        for t in transactions:
            if (
                t.get_transaction_id is not None
                and t.get_transaction_id != ""
                and (
                    date_time - timedelta(minutes=1)
                    < to_bank_time(t.get_timestamp)
                    <= date_time
                )
            ):
                transaction_set.add(t.get_transaction_id)

        if len(transaction_set) >= 5:
            return True

        return False

    def is_a_new_recipient(
        self,
        transaction: Transaction,
        date_time: datetime,
        client_id: Optional[str],
        history: AuditLog,
    ) -> bool:
        if client_id is None or client_id == "":
            return False

        if transaction.get_transaction_type != TransactionType.TRANSFER:
            return False

        date_time = to_bank_time(date_time)
        client_transfers = history.find(
            client_id=client_id, event_type=AuditEventType.TRANSACTION_SUCCEEDED
        )
        transaction_id = str(transaction.get_id)
        recipient_number = transaction.get_recipient_account_number
        recipient_bank_id = transaction.get_recipient_bank_id
        for event in client_transfers:
            details = event.to_dict()["details"]
            if (
                to_bank_time(event.get_timestamp) <= date_time
                and event.get_transaction_id != transaction_id
                and details.get("transaction_type") == TransactionType.TRANSFER.value
                and details.get("recipient_account_number") == recipient_number
                and details.get("recipient_bank_id") == recipient_bank_id
            ):
                return False

        return True
