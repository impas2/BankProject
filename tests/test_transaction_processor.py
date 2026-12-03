from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from models.account.abstract_account import AccountStatus
from models.account.account_errors import InvalidOperationError
from models.account.bank_account import BankAccount
from models.account.premium_account import PremiumAccount
from models.account.savings_account import SavingsAccount
from models.audit.audit_event import AuditEventSeverity, AuditEventType
from models.audit.audit_log import AuditLog
from models.bank import Bank
from models.client.client import Client
from models.common.bank_time import BANK_TIMEZONE
from models.common.currency import Currency
from models.common.currency_converter import CurrencyConverter
from models.compliance.risk_analyzer import RiskAnalyzer
from models.operations.operations_error import TemporaryTransactionError
from models.operations.transaction import (
    Transaction,
    TransactionStatus,
    TransactionType,
)
from models.operations.transaction_processor import TransactionProcessor
from models.operations.transaction_queue import TransactionQueue


@pytest.fixture
def sender(account_creation_data: dict[str, Any]) -> BankAccount:
    return BankAccount(
        **account_creation_data,
        account_number="sender",
        balance=Decimal("100"),
    )


@pytest.fixture
def recipient(account_creation_data: dict[str, Any]) -> BankAccount:
    details = {**account_creation_data, "account_id": uuid4()}
    return BankAccount(
        **details,
        account_number="recipient",
        balance=Decimal("20"),
    )


@pytest.fixture
def queue() -> TransactionQueue:
    return TransactionQueue()


@pytest.fixture
def sender_client(sender: BankAccount) -> Client:
    return Client(sender.person, [sender.account_number], [], "sender-secret")


@pytest.fixture
def recipient_client(recipient: BankAccount) -> Client:
    return Client(recipient.person, [recipient.account_number], [], "recipient-secret")


@pytest.fixture
def bank(
    sender: BankAccount,
    recipient: BankAccount,
    sender_client: Client,
    recipient_client: Client,
) -> Bank:
    return Bank([sender_client, recipient_client], [sender, recipient])


@pytest.fixture
def audit_log(tmp_path: Path) -> AuditLog:
    return AuditLog(str(tmp_path / "processor-audit.csv"))


@pytest.fixture
def processing_time() -> datetime:
    return datetime(2026, 10, 26, 12, 0)


@pytest.fixture
def risk_analyser() -> RiskAnalyzer:
    return RiskAnalyzer()


@pytest.fixture
def known_recipient_history(
    audit_log: AuditLog,
    sender: BankAccount,
    recipient: BankAccount,
    sender_client: Client,
    processing_time: datetime,
) -> None:
    """Знакомый получатель для тестов остальных правил и обработки операций."""
    audit_log.record_event(
        event_type=AuditEventType.TRANSACTION_SUCCEEDED,
        event_severity=AuditEventSeverity.INFO,
        message="Previous successful transfer",
        details={
            "transaction_type": TransactionType.TRANSFER.value,
            "sender_account_number": sender.account_number,
            "recipient_account_number": recipient.account_number,
        },
        client_id=str(sender_client.id),
        transaction_id=str(uuid4()),
        timestamp=processing_time - timedelta(days=30),
    )


@pytest.fixture
def currency_converter() -> CurrencyConverter:
    return CurrencyConverter()


@pytest.fixture
def processor(
    bank: Bank,
    queue: TransactionQueue,
    audit_log: AuditLog,
    risk_analyser: RiskAnalyzer,
    currency_converter: CurrencyConverter,
    processing_time: datetime,
    known_recipient_history: None,
) -> TransactionProcessor:
    return TransactionProcessor(
        bank,
        queue,
        audit_log,
        risk_analyser=risk_analyser,
        currency_converter=currency_converter,
        clock=lambda: processing_time,
    )


@pytest.fixture
def record_previous_transactions(
    audit_log: AuditLog, processing_time: datetime
) -> Callable[..., None]:
    def record(client_id: str, count: int = 4) -> None:
        for index in range(count):
            audit_log.record_event(
                event_type=AuditEventType.TRANSACTION_STARTED,
                event_severity=AuditEventSeverity.INFO,
                message="Previous transaction started",
                details={},
                client_id=client_id,
                transaction_id=str(uuid4()),
                timestamp=processing_time - timedelta(seconds=(index + 1) * 5),
            )

    return record


@pytest.fixture
def make_transaction(
    sender: BankAccount, recipient: BankAccount
) -> Callable[..., Transaction]:
    def make(
        transaction_type: TransactionType = TransactionType.TRANSFER,
        *,
        amount: Decimal = Decimal("20"),
        currency: Currency = Currency.USD,
        commission_amount: Decimal = Decimal("0"),
        recipient_bank_id: str | None = None,
    ) -> Transaction:
        return Transaction(
            transaction_type=transaction_type,
            amount=amount,
            currency=currency,
            commission_amount=commission_amount,
            acceptor_account_number=sender.account_number,
            recipient_account_number=recipient.account_number,
            recipient_bank_id=recipient_bank_id,
        )

    return make


@pytest.fixture
def fail_operation(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Подменяет одну операцию; при необходимости сначала меняет реальный баланс."""

    def patch(
        account: BankAccount,
        operation: str,
        error: Exception,
        *,
        after_change: bool = True,
    ) -> None:
        original = getattr(account, operation)

        def failing_operation(amount: Decimal, currency: Currency) -> None:
            if after_change:
                original(amount, currency)
            raise error

        monkeypatch.setattr(account, operation, failing_operation)

    return patch


@pytest.fixture
def adjustable_clock(
    processing_time: datetime,
) -> tuple[Callable[[], datetime], Callable[[int], None]]:
    now = processing_time

    def advance_clock(seconds: int) -> None:
        nonlocal now
        now += timedelta(seconds=seconds)

    return lambda: now, advance_clock


class TestTransactionProcessorRetry:
    @pytest.fixture
    def retry_processor(
        self,
        bank: Bank,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        adjustable_clock: tuple[Callable[[], datetime], Callable[[int], None]],
        known_recipient_history: None,
    ) -> tuple[TransactionProcessor, Callable[[int], None]]:
        clock, advance_clock = adjustable_clock
        processor = TransactionProcessor(
            bank,
            queue,
            audit_log,
            clock=clock,
            risk_analyser=risk_analyser,
            currency_converter=CurrencyConverter(),
        )
        return processor, advance_clock

    def test_temporary_transfer_error_rolls_back_and_retries_when_due(
        self,
        retry_processor: tuple[TransactionProcessor, Callable[[int], None]],
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        processing_time: datetime,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        processor, advance_clock = retry_processor
        error = TemporaryTransactionError("Recipient service unavailable")
        original_deposit = recipient.deposit
        fail_operation(recipient, "deposit", error, after_change=True)
        transaction = make_transaction(commission_amount=Decimal("3"))
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.PENDING
        assert transaction.retry_count == 1
        assert transaction.get_error_message == ""
        assert sender.get_balance == Decimal(100)
        assert recipient.get_balance == Decimal(20)
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_RETRY_SCHEDULED,
        ]
        scheduled = events[-1]
        assert scheduled.get_severity is AuditEventSeverity.WARNING
        details = scheduled.to_dict()["details"]
        assert details["error_type"] == "TemporaryTransactionError"
        assert details["error_message"] == str(error)
        assert details["attempt_number"] == "1"
        assert details["max_attempts"] == "3"
        assert datetime.fromisoformat(details["available_at"]) == (
            processing_time + timedelta(seconds=5)
        )

        monkeypatch.setattr(recipient, "deposit", original_deposit)
        advance_clock(4)
        processor.process_all()
        assert transaction.status is TransactionStatus.PENDING
        assert transaction.retry_count == 1
        assert sender.get_balance == Decimal(100)
        assert recipient.get_balance == Decimal(20)

        advance_clock(1)
        processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert transaction.retry_count == 2
        assert sender.get_balance == Decimal(77)
        assert recipient.get_balance == Decimal(40)
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_RETRY_SCHEDULED,
            AuditEventType.TRANSACTION_RETRY_STARTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]

    def test_temporary_error_becomes_final_on_third_attempt(
        self,
        retry_processor: tuple[TransactionProcessor, Callable[[int], None]],
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
    ) -> None:
        processor, advance_clock = retry_processor
        error = TemporaryTransactionError("Withdrawal service unavailable")
        fail_operation(sender, "withdraw", error, after_change=True)
        transaction = make_transaction(TransactionType.WITHDRAW)
        queue.add(transaction, None)

        for attempt in (1, 2):
            processor.process_all()
            assert transaction.status is TransactionStatus.PENDING
            assert transaction.retry_count == attempt
            assert sender.get_balance == Decimal(100)
            advance_clock(5)

        processor.process_all()
        assert transaction.status is TransactionStatus.FAILED
        assert transaction.get_error_message == str(error)
        assert sender.get_balance == Decimal(100)

        advance_clock(5)
        processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert transaction.retry_count == 3
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_RETRY_SCHEDULED,
            AuditEventType.TRANSACTION_RETRY_STARTED,
            AuditEventType.TRANSACTION_RETRY_SCHEDULED,
            AuditEventType.TRANSACTION_RETRY_STARTED,
            AuditEventType.TRANSACTION_FAILED,
        ]
        failure_details = events[-1].to_dict()["details"]
        assert failure_details["error_type"] == "TemporaryTransactionError"

    def test_canceled_retry_cannot_debit_after_it_becomes_due(
        self,
        retry_processor: tuple[TransactionProcessor, Callable[[int], None]],
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
    ) -> None:
        processor, advance_clock = retry_processor
        fail_operation(recipient, "deposit", TemporaryTransactionError("Service busy"))
        transaction = make_transaction(commission_amount=Decimal("3"))
        queue.add(transaction, None)
        processor.process_all()

        assert transaction.status is TransactionStatus.PENDING
        assert queue.cancel(transaction.get_id)
        following = make_transaction(TransactionType.WITHDRAW)
        queue.add(following, None)
        advance_clock(5)
        processor.process_all()

        assert transaction.status is TransactionStatus.CANCELED
        assert transaction.retry_count == 1
        assert following.status is TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal("80")
        assert recipient.get_balance == Decimal("20")
        assert not audit_log.find(
            transaction_id=transaction.get_id,
            event_type=AuditEventType.TRANSACTION_RETRY_STARTED,
        )

    def test_recipient_frozen_while_waiting_for_retry_causes_final_failure(
        self,
        retry_processor: tuple[TransactionProcessor, Callable[[int], None]],
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
    ) -> None:
        processor, advance_clock = retry_processor
        fail_operation(recipient, "deposit", TemporaryTransactionError("Service busy"))
        transaction = make_transaction()
        queue.add(transaction, None)
        processor.process_all()

        assert transaction.status is TransactionStatus.PENDING
        recipient.account_status = AccountStatus.FROZEN
        advance_clock(5)
        processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert transaction.retry_count == 2
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_RETRY_SCHEDULED,
            AuditEventType.TRANSACTION_RETRY_STARTED,
            AuditEventType.TRANSACTION_FAILED,
        ]
        assert events[-1].to_dict()["details"]["error_type"] == "AccountFrozenError"


class TestTransferConversion:
    def test_converts_principal_and_charges_commission_in_sender_currency(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        recipient.currency = Currency.EUR
        transaction = make_transaction(commission_amount=Decimal("3"))
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal("77")
        assert recipient.get_balance == Decimal("36")
        success = audit_log.find(
            transaction_id=transaction.get_id,
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
        )[0].to_dict()["details"]
        assert success["sender_account_id"] == str(sender.account_id)
        assert success["sender_balance_after"] == "77"
        assert success["sender_currency"] == "USD"
        assert success["recipient_account_id"] == str(recipient.account_id)
        assert success["recipient_balance_after"] == "36.00"
        assert success["recipient_currency"] == "EUR"

    def test_missing_rate_fails_transfer_and_processing_continues(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        currency_converter: CurrencyConverter,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delitem(
            currency_converter.exchanger.rates, (Currency.USD, Currency.RUB)
        )
        fail_operation(
            sender,
            "withdraw",
            AssertionError("must fail before debit"),
            after_change=False,
        )
        recipient.currency = Currency.RUB
        transfer = make_transaction()
        following = make_transaction(TransactionType.DEPOSIT, currency=Currency.RUB)
        queue.add(transfer, None)
        queue.add(following, None)

        processor.process_all()

        assert transfer.status is TransactionStatus.FAILED
        assert following.status is TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("40")
        events = audit_log.find(
            transaction_id=transfer.get_id, event_type=AuditEventType.TRANSACTION_FAILED
        )
        assert len(events) == 1
        assert events[0].to_dict()["details"]["error_type"] == "CurrencyNotFoundError"

    def test_rejects_credit_rounded_to_zero_before_debit(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
    ) -> None:
        sender.currency = Currency.RUB
        fail_operation(
            sender,
            "withdraw",
            AssertionError("must fail before debit"),
            after_change=False,
        )
        transaction = make_transaction(
            amount=Decimal("0.01"),
            currency=Currency.RUB,
            commission_amount=Decimal("3"),
        )
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert "rounds to zero" in transaction.get_error_message
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")


class TestExternalTransfer:
    @pytest.fixture
    def external_account(self, account_creation_data: dict[str, Any]) -> BankAccount:
        return BankAccount(
            **{**account_creation_data, "account_id": uuid4()},
            account_number="recipient",
            balance=Decimal("20"),
        )

    @pytest.fixture
    def external_client(self, external_account: BankAccount) -> Client:
        return Client(
            external_account.person,
            [external_account.account_number],
            [],
            "external-secret",
        )

    @pytest.fixture
    def external_processor(
        self,
        bank: Bank,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        adjustable_clock: tuple[Callable[[], datetime], Callable[[int], None]],
        known_recipient_history: None,
        external_account: BankAccount,
        external_client: Client,
    ) -> TransactionProcessor:
        clock, _ = adjustable_clock
        return TransactionProcessor(
            bank,
            queue,
            audit_log,
            clock=clock,
            risk_analyser=risk_analyser,
            external_banks={"other-bank": Bank([external_client], [external_account])},
            currency_converter=CurrencyConverter(),
        )

    @pytest.mark.parametrize(
        ("amount", "target_currency", "fee", "sender_after", "recipient_after"),
        [
            pytest.param("20", Currency.EUR, "0.20", "79.80", "36.00", id="converted"),
            pytest.param(
                "0.50", Currency.USD, "0.01", "99.49", "20.50", id="rounded-fee"
            ),
        ],
    )
    def test_sender_bank_charges_one_percent_and_routes_to_external_account(
        self,
        external_processor: TransactionProcessor,
        external_account: BankAccount,
        external_client: Client,
        audit_log: AuditLog,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        amount: str,
        target_currency: Currency,
        fee: str,
        sender_after: str,
        recipient_after: str,
    ) -> None:
        external_account.currency = target_currency
        transaction = make_transaction(
            amount=Decimal(amount),
            commission_amount=Decimal("3"),
            recipient_bank_id="other-bank",
        )
        queue.add(transaction, None)

        external_processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert transaction.get_commission_amount == Decimal(fee)
        assert sender.get_balance == Decimal(sender_after)
        assert recipient.get_balance == Decimal("20")
        assert external_account.get_balance == Decimal(recipient_after)
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        assert events[1].to_dict()["details"]["risk_reasons"] == "New recipient"
        details = events[-1].to_dict()["details"]
        assert details["recipient_bank_id"] == "other-bank"
        assert details["recipient_client_id"] == str(external_client.id)
        assert details["commission_amount"] == fee

    def test_unknown_bank_cannot_route_to_a_local_account(
        self,
        external_processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        transaction = make_transaction(recipient_bank_id="unknown-bank")
        queue.add(transaction, None)

        external_processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert "unknown-bank" in transaction.get_error_message
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    def test_external_credit_failure_refunds_sender_and_fee(
        self,
        external_processor: TransactionProcessor,
        external_account: BankAccount,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
    ) -> None:
        fail_operation(
            external_account, "deposit", InvalidOperationError("Credit denied")
        )
        transaction = make_transaction(recipient_bank_id="other-bank")
        queue.add(transaction, None)

        external_processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert transaction.get_commission_amount == Decimal("0")
        assert sender.get_balance == Decimal("100")
        assert external_account.get_balance == Decimal("20")
        events = audit_log.find(transaction_id=transaction.get_id)
        assert all(
            "sender_balance_after" not in event.to_dict()["details"]
            and "recipient_balance_after" not in event.to_dict()["details"]
            for event in events
        )

    @pytest.mark.parametrize(
        ("amount", "status", "sender_after", "recipient_after"),
        [
            pytest.param("99.01", TransactionStatus.SUCCESS, "0", "119.01", id="exact"),
            pytest.param(
                "99.02", TransactionStatus.FAILED, "100", "20", id="short-one-cent"
            ),
        ],
    )
    def test_available_balance_must_cover_external_fee(
        self,
        external_processor: TransactionProcessor,
        external_account: BankAccount,
        queue: TransactionQueue,
        sender: BankAccount,
        make_transaction: Callable[..., Transaction],
        amount: str,
        status: TransactionStatus,
        sender_after: str,
        recipient_after: str,
    ) -> None:
        transaction = make_transaction(
            amount=Decimal(amount), recipient_bank_id="other-bank"
        )
        queue.add(transaction, None)

        external_processor.process_all()

        assert transaction.status is status
        assert sender.get_balance == Decimal(sender_after)
        assert external_account.get_balance == Decimal(recipient_after)

    def test_missing_external_account_cannot_route_to_a_local_account(
        self,
        external_processor: TransactionProcessor,
        audit_log: AuditLog,
        queue: TransactionQueue,
        sender: BankAccount,
    ) -> None:
        transaction = Transaction(
            transaction_type=TransactionType.TRANSFER,
            amount=Decimal("20"),
            currency=Currency.USD,
            acceptor_account_number=sender.account_number,
            recipient_account_number=sender.account_number,
            recipient_bank_id="other-bank",
        )
        queue.add(transaction, None)

        external_processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert sender.get_balance == Decimal("100")
        events = audit_log.find(
            transaction_id=transaction.get_id,
            event_type=AuditEventType.TRANSACTION_FAILED,
        )
        assert len(events) == 1
        assert (
            events[0].to_dict()["details"]["error_type"] == "RecipientAccountNotFound"
        )

    def test_retry_of_converted_external_transfer_charges_fee_once(
        self,
        external_processor: TransactionProcessor,
        adjustable_clock: tuple[Callable[[], datetime], Callable[[int], None]],
        external_account: BankAccount,
        audit_log: AuditLog,
        queue: TransactionQueue,
        sender: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, advance_clock = adjustable_clock
        external_account.currency = Currency.EUR
        original_deposit = external_account.deposit
        fail_operation(
            external_account, "deposit", TemporaryTransactionError("Service busy")
        )
        transaction = make_transaction(recipient_bank_id="other-bank")
        queue.add(transaction, None)
        external_processor.process_all()

        assert transaction.status is TransactionStatus.PENDING
        assert sender.get_balance == Decimal("100")
        assert external_account.get_balance == Decimal("20")

        monkeypatch.setattr(external_account, "deposit", original_deposit)
        advance_clock(5)
        external_processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert transaction.retry_count == 2
        assert sender.get_balance == Decimal("79.80")
        assert external_account.get_balance == Decimal("36")
        events = audit_log.find(
            transaction_id=transaction.get_id,
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
        )
        assert len(events) == 1
        details = events[0].to_dict()["details"]
        assert details["commission_amount"] == "0.20"
        assert details["attempt_number"] == "2"


class TestTransferCommission:
    @pytest.mark.parametrize(
        ("commission", "remaining"),
        [(Decimal("0"), "80"), (Decimal("3"), "77"), (Decimal("80"), "0")],
    )
    def test_sender_pays_commission_and_recipient_receives_only_amount(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        commission: Decimal,
        remaining: str,
    ) -> None:
        transaction = make_transaction(commission_amount=commission)
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status == TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal(remaining)
        assert recipient.get_balance == Decimal("40")
        assert transaction.get_amount == Decimal("20")
        assert transaction.get_commission_amount == commission
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        for event in events:
            assert event.to_dict()["details"]["commission_amount"] == str(commission)
            assert event.to_dict()["details"]["amount"] == "20"
        audit_log.save_events()
        audit_log.load_events()
        assert [
            event.to_dict()
            for event in audit_log.find(transaction_id=transaction.get_id)
        ] == [event.to_dict() for event in events]

    @pytest.mark.parametrize("commission", [Decimal("80.01"), Decimal("81")])
    def test_balance_must_cover_amount_and_commission(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        commission: Decimal,
    ) -> None:
        transaction = make_transaction(commission_amount=commission)
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status == TransactionStatus.FAILED
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        failure = audit_log.find(transaction_id=transaction.get_id)[-1].to_dict()
        assert failure["details"]["error_type"] == "InsufficientFundsError"
        assert failure["details"]["commission_amount"] == str(commission)

    def test_invalid_commission_is_rejected_without_balance_changes(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        invalid_nonnegative_decimal: Any,
    ) -> None:
        transaction = make_transaction(commission_amount=invalid_nonnegative_decimal)
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status == TransactionStatus.FAILED
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_FAILED,
        ]
        assert events[-1].to_dict()["details"]["error_type"] == "InvalidOperationError"

    def test_positive_commission_cannot_hide_negative_transfer_amount(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def unexpected_withdraw(*args: Any) -> None:
            pytest.fail("An invalid transfer must not reach withdrawal")

        monkeypatch.setattr(sender, "withdraw", unexpected_withdraw)
        transaction = make_transaction(
            amount=Decimal("-1"), commission_amount=Decimal("3")
        )
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status == TransactionStatus.FAILED
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    @pytest.mark.parametrize("operation", ["withdraw", "deposit"])
    @pytest.mark.parametrize("after_change", [False, True])
    @pytest.mark.parametrize("error_type", [InvalidOperationError, RuntimeError])
    def test_rollback_restores_transfer_and_commission(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        operation: str,
        after_change: bool,
        error_type: type[Exception],
    ) -> None:
        error = error_type("Transfer failed")
        account = sender if operation == "withdraw" else recipient
        fail_operation(account, operation, error, after_change=after_change)
        transaction = make_transaction(commission_amount=Decimal("3"))
        queue.add(transaction, None)

        if error_type is RuntimeError:
            with pytest.raises(RuntimeError) as raised:
                processor.process_all()
            assert raised.value is error
        else:
            processor.process_all()

        assert transaction.status == TransactionStatus.FAILED
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_FAILED,
        ]
        assert events[-1].to_dict()["details"]["commission_amount"] == "3"
        assert events[-1].to_dict()["details"]["error_type"] == error_type.__name__

    @pytest.mark.parametrize("account_type", [SavingsAccount, PremiumAccount])
    def test_account_restrictions_apply_to_total_debit(
        self,
        account_creation_data: dict[str, Any],
        recipient: BankAccount,
        audit_log: AuditLog,
        queue: TransactionQueue,
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        account_type: type[BankAccount],
    ) -> None:
        if account_type is SavingsAccount:
            sender = SavingsAccount(**account_creation_data, min_balance=Decimal("80"))
            expected_error = "InsufficientFundsError"
        else:
            sender = PremiumAccount(
                **account_creation_data, withdrawal_limit=Decimal("22")
            )
            expected_error = "InvalidOperationError"
        sender.deposit(Decimal("100"), Currency.USD)
        transaction = Transaction(
            TransactionType.TRANSFER,
            Decimal("20"),
            Currency.USD,
            recipient.account_number,
            sender.account_number,
            commission_amount=Decimal("3"),
        )
        queue.add(transaction, None)
        processor = TransactionProcessor(
            Bank([], [sender, recipient]),
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: processing_time,
            currency_converter=CurrencyConverter(),
        )

        processor.process_all()

        assert transaction.status == TransactionStatus.FAILED
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        assert (
            audit_log.find(transaction_id=transaction.get_id)[-1].to_dict()["details"][
                "error_type"
            ]
            == expected_error
        )

    @pytest.mark.parametrize("fail_deposit", [False, True])
    def test_premium_fee_is_charged_once_and_also_rolled_back(
        self,
        account_creation_data: dict[str, Any],
        recipient: BankAccount,
        audit_log: AuditLog,
        queue: TransactionQueue,
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        fail_operation: Callable[..., None],
        fail_deposit: bool,
    ) -> None:
        sender = PremiumAccount(
            **account_creation_data,
            withdrawal_limit=Decimal("30"),
            overdraft_limit=Decimal("10"),
            withdrawal_fee=Decimal("2"),
        )
        sender.deposit(Decimal("20"), Currency.USD)
        if fail_deposit:
            fail_operation(
                recipient, "deposit", InvalidOperationError("Deposit failed")
            )
        transaction = Transaction(
            TransactionType.TRANSFER,
            Decimal("20"),
            Currency.USD,
            recipient.account_number,
            sender.account_number,
            commission_amount=Decimal("3"),
        )
        queue.add(transaction, None)
        processor = TransactionProcessor(
            Bank([], [sender, recipient]),
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: processing_time,
            currency_converter=CurrencyConverter(),
        )

        processor.process_all()

        assert transaction.status == (
            TransactionStatus.FAILED if fail_deposit else TransactionStatus.SUCCESS
        )
        assert sender.get_balance == Decimal("20" if fail_deposit else "-5")
        assert recipient.get_balance == Decimal("20" if fail_deposit else "40")

    def test_high_risk_transfer_does_not_charge_commission(
        self,
        bank: Bank,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        make_transaction: Callable[..., Transaction],
        sender: BankAccount,
        recipient: BankAccount,
    ) -> None:
        transaction = make_transaction(commission_amount=Decimal("3"))
        queue.add(transaction, None)
        processor = TransactionProcessor(
            bank,
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: datetime(2026, 10, 26, 2),
            currency_converter=CurrencyConverter(),
        )

        processor.process_all()

        assert transaction.status == TransactionStatus.BLOCKED
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_BLOCKED,
        ]
        assert all(
            event.to_dict()["details"]["commission_amount"] == "3" for event in events
        )


class TestTransactionProcessorTime:
    @pytest.mark.parametrize(
        ("utc_time", "expected_status", "sender_balance", "recipient_balance"),
        [
            (
                datetime(2026, 10, 26, 21, tzinfo=timezone.utc),
                TransactionStatus.BLOCKED,
                "100",
                "20",
            ),
            (
                datetime(2026, 10, 27, 2, tzinfo=timezone.utc),
                TransactionStatus.SUCCESS,
                "80",
                "40",
            ),
        ],
    )
    def test_utc_clock_and_legacy_csv_history_use_moscow_time(
        self,
        bank: Bank,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        known_recipient_history: None,
        make_transaction: Callable[..., Transaction],
        sender: BankAccount,
        recipient: BankAccount,
        utc_time: datetime,
        expected_status: TransactionStatus,
        sender_balance: str,
        recipient_balance: str,
    ) -> None:
        audit_log.save_events()
        audit_log.load_events()
        transaction = make_transaction()
        queue.add(transaction, utc_time.astimezone(BANK_TIMEZONE).replace(tzinfo=None))
        processor = TransactionProcessor(
            bank,
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: utc_time,
            currency_converter=CurrencyConverter(),
        )

        processor.process_all()

        assert transaction.status == expected_status
        assert sender.get_balance == Decimal(sender_balance)
        assert recipient.get_balance == Decimal(recipient_balance)
        events = audit_log.find(transaction_id=transaction.get_id)
        assert events
        assert all(event.get_timestamp == utc_time for event in events)
        assert not any(
            event.get_event_type == AuditEventType.TRANSACTION_FAILED
            for event in events
        )


class TestTransactionProcessorAudit:
    @pytest.mark.parametrize("transaction_type", list(TransactionType))
    def test_success_records_one_result_with_owner_and_operation_details(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        sender_client: Client,
        recipient_client: Client,
        make_transaction: Callable[..., Transaction],
        transaction_type: TransactionType,
    ) -> None:
        transaction = make_transaction(transaction_type)
        queue.add(transaction, None)

        processor.process_all()

        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        initiator = (
            recipient_client
            if transaction_type == TransactionType.DEPOSIT
            else sender_client
        )
        expected_details = {
            "transaction_type": transaction_type.value,
            "sender_account_number": (
                "" if transaction_type == TransactionType.DEPOSIT else "sender"
            ),
            "recipient_account_number": (
                "" if transaction_type == TransactionType.WITHDRAW else "recipient"
            ),
            "amount": "20",
            "commission_amount": "0",
            "currency": "USD",
            "attempt_number": "1",
        }
        if transaction_type != TransactionType.WITHDRAW:
            expected_details["recipient_client_id"] = str(recipient_client.id)
        for event in events:
            assert event.get_client_id == str(initiator.id)
            assert event.get_transaction_id == str(transaction.get_id)
            assert event.get_severity is AuditEventSeverity.INFO
        assert events[0].to_dict()["details"] == expected_details
        if transaction_type != TransactionType.DEPOSIT:
            expected_details.update(
                sender_account_id=str(sender.account_id),
                sender_currency="USD",
                sender_balance_after="80",
            )
        if transaction_type != TransactionType.WITHDRAW:
            expected_details.update(
                recipient_account_id=str(recipient.account_id),
                recipient_currency="USD",
                recipient_balance_after="40",
            )
        assert events[1].to_dict()["details"] == expected_details
        assert events[-1].to_dict()["message"] == "Transaction succeeded"
        assert events[0].get_event_id != events[1].get_event_id
        assert (
            audit_log.find(client_id=initiator.id, transaction_id=transaction.get_id)
            == events
        )

        # Повторный вызов для уже завершённой транзакции не создаёт новые события.
        processor.process_next(transaction)
        assert audit_log.find(transaction_id=transaction.get_id) == events

    @pytest.mark.parametrize("transaction_type", list(TransactionType))
    @pytest.mark.parametrize("error_type", [InvalidOperationError, RuntimeError])
    def test_failure_is_recorded_once_after_rollback(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender: BankAccount,
        recipient: BankAccount,
        sender_client: Client,
        recipient_client: Client,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        transaction_type: TransactionType,
        error_type: type[Exception],
    ) -> None:
        error = error_type("Ошибка после изменения баланса")
        account = sender if transaction_type == TransactionType.WITHDRAW else recipient
        operation = (
            "withdraw" if transaction_type == TransactionType.WITHDRAW else "deposit"
        )
        fail_operation(account, operation, error)
        transaction = make_transaction(transaction_type)
        queue.add(transaction, None)

        if error_type is RuntimeError:
            with pytest.raises(RuntimeError) as exc_info:
                processor.process_all()
            assert exc_info.value is error
        else:
            processor.process_all()

        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_FAILED,
        ]
        initiator = (
            recipient_client
            if transaction_type == TransactionType.DEPOSIT
            else sender_client
        )
        assert all(event.get_client_id == str(initiator.id) for event in events)
        failure = events[-1].to_dict()
        assert failure["details"]["error_type"] == error_type.__name__
        assert failure["details"]["error_message"] == str(error)
        assert failure["details"]["attempt_number"] == "1"
        assert str(error) in failure["message"]
        assert "error_type" not in events[0].to_dict()["details"]
        assert audit_log.find(min_severity=AuditEventSeverity.ERROR) == [events[-1]]
        assert transaction.status is TransactionStatus.FAILED
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    @pytest.mark.parametrize(
        ("sender_number", "recipient_number", "error_type"),
        [
            ("missing", "recipient", "AcceptorAccountNotFound"),
            ("sender", "missing", "RecipientAccountNotFound"),
        ],
    )
    def test_missing_account_is_recorded_as_failure(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender_number: str,
        recipient_number: str,
        error_type: str,
    ) -> None:
        transaction = Transaction(
            TransactionType.TRANSFER,
            Decimal("20"),
            Currency.USD,
            recipient_number,
            sender_number,
        )
        queue.add(transaction, None)

        processor.process_all()

        events = audit_log.find(transaction_id=transaction.get_id)
        expected_types = [AuditEventType.TRANSACTION_STARTED]
        if recipient_number == "missing":
            expected_types.append(AuditEventType.RISK_DETECTED)
        expected_types.append(AuditEventType.TRANSACTION_FAILED)
        assert [event.get_event_type for event in events] == expected_types
        assert events[-1].to_dict()["details"]["error_type"] == error_type

    def test_unexpected_account_lookup_error_is_audited_and_propagated(
        self,
        processor: TransactionProcessor,
        bank: Bank,
        queue: TransactionQueue,
        audit_log: AuditLog,
        make_transaction: Callable[..., Transaction],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        error = RuntimeError("Account lookup failed")

        def fail_lookup(account_number: str) -> None:
            raise error

        monkeypatch.setattr(bank, "search_accounts_by_num", fail_lookup)
        transaction = make_transaction()
        queue.add(transaction, None)

        with pytest.raises(RuntimeError) as exc_info:
            processor.process_all()

        assert exc_info.value is error
        assert transaction.status is TransactionStatus.FAILED
        assert [
            event.get_event_type
            for event in audit_log.find(transaction_id=transaction.get_id)
        ] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_FAILED,
        ]

    def test_unknown_operation_type_is_audited_as_failure(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        transaction = make_transaction("unknown")
        queue.add(transaction, None)

        processor.process_all()

        events = audit_log.find(transaction_id=transaction.get_id)
        assert transaction.status is TransactionStatus.FAILED
        assert len(events) == 2
        assert events[-1].get_event_type is AuditEventType.TRANSACTION_FAILED
        assert events[-1].to_dict()["details"]["error_type"] == "InvalidOperationError"

    def test_retry_has_its_own_start_event_and_attempt_number(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        make_transaction: Callable[..., Transaction],
        processing_time: datetime,
    ) -> None:
        transaction = make_transaction()
        queue.add(transaction, None)
        assert queue.take_ready(processing_time) is transaction
        # Первая попытка уже состоялась; очередь получила запрос на повтор.
        transaction.increment_retry_count()
        queue.schedule_retry(transaction.get_id, processing_time)

        processor.process_all()

        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_RETRY_STARTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        assert events[0].to_dict()["message"] == "Transaction retry started"
        assert all(
            event.to_dict()["details"]["attempt_number"] == "2" for event in events
        )

    def test_processor_passes_actual_event_times_to_audit(
        self,
        bank: Bank,
        queue: TransactionQueue,
        audit_log: AuditLog,
        make_transaction: Callable[..., Transaction],
        risk_analyser: RiskAnalyzer,
        known_recipient_history: None,
    ) -> None:
        started_at = datetime(2026, 10, 24, 12, 0, 0, 123456)
        finished_at = started_at + timedelta(seconds=7)
        times = iter([started_at, finished_at])
        processor = TransactionProcessor(
            bank,
            queue,
            audit_log,
            clock=lambda: next(times),
            risk_analyser=risk_analyser,
            currency_converter=CurrencyConverter(),
        )
        transaction = make_transaction()
        transaction.status = TransactionStatus.PROCESSING

        processor.process_next(transaction)

        assert [
            event.get_timestamp
            for event in audit_log.find(transaction_id=transaction.get_id)
        ] == [
            started_at,
            finished_at,
        ]

    def test_processor_history_survives_csv_and_uuid_search(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        audit_log: AuditLog,
        sender_client: Client,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        transaction = make_transaction()
        queue.add(transaction, None)
        processor.process_all()
        expected = [
            event.to_dict()
            for event in audit_log.find(transaction_id=transaction.get_id)
        ]
        assert len(audit_log.find(transaction_id=transaction.get_id)) == 2

        audit_log.save_events()
        audit_log.load_events()

        for client_id in (sender_client.id, str(sender_client.id)):
            for transaction_id in (transaction.get_id, str(transaction.get_id)):
                events = audit_log.find(
                    client_id=client_id, transaction_id=transaction_id
                )
                assert [event.to_dict() for event in events] == expected

    def test_unknown_client_is_not_replaced_with_account_number(
        self,
        sender: BankAccount,
        recipient: BankAccount,
        queue: TransactionQueue,
        audit_log: AuditLog,
        make_transaction: Callable[..., Transaction],
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
    ) -> None:
        processor = TransactionProcessor(
            Bank([], [sender, recipient]),
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: processing_time,
            currency_converter=CurrencyConverter(),
        )
        transaction = make_transaction()
        queue.add(transaction, None)

        processor.process_all()
        audit_log.save_events()
        audit_log.load_events()

        assert len(audit_log.get_events()) == 2
        assert all(event.get_client_id is None for event in audit_log.get_events())


class TestTransactionProcessorRisk:
    def test_successful_first_transfer_makes_recipient_familiar_for_next_transfer(
        self,
        bank: Bank,
        sender: BankAccount,
        recipient: BankAccount,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        processor = TransactionProcessor(
            bank,
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: processing_time,
            currency_converter=CurrencyConverter(),
        )
        first = make_transaction()
        queue.add(first, None)

        processor.process_all()

        assert first.status is TransactionStatus.SUCCESS
        first_events = audit_log.find(transaction_id=first.get_id)
        assert [event.get_event_type for event in first_events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        assert first_events[1].to_dict()["details"]["risk_score"] == "1"
        assert first_events[1].to_dict()["details"]["risk_reasons"] == "New recipient"

        second = make_transaction()
        queue.add(second, None)
        processor.process_all()

        assert second.status is TransactionStatus.SUCCESS
        assert [
            event.get_event_type
            for event in audit_log.find(transaction_id=second.get_id)
        ] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        assert sender.get_balance == Decimal("60")
        assert recipient.get_balance == Decimal("60")

    def test_blocked_transfer_does_not_make_recipient_familiar_but_success_does(
        self,
        bank: Bank,
        sender: BankAccount,
        recipient: BankAccount,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        sender.deposit(Decimal("1900"), Currency.USD)
        processor = TransactionProcessor(
            bank,
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: processing_time,
            currency_converter=CurrencyConverter(),
        )
        for _ in range(2):
            transaction = make_transaction(amount=Decimal("1000"))
            queue.add(transaction, None)

            processor.process_all()

            assert transaction.status is TransactionStatus.BLOCKED
            assert sender.get_balance == Decimal("2000")
            assert recipient.get_balance == Decimal("20")
            events = audit_log.find(transaction_id=transaction.get_id)
            assert [event.get_event_type for event in events] == [
                AuditEventType.TRANSACTION_STARTED,
                AuditEventType.RISK_DETECTED,
                AuditEventType.TRANSACTION_BLOCKED,
            ]
            details = events[-1].to_dict()["details"]
            assert details["risk_score"] == "3"
            assert details["risk_level"] == "HIGH"
            assert details["risk_reasons"] == "Large transfer amount; New recipient"
            assert details["has_blocking_rules"] == "False"

        small_transfer = make_transaction()
        queue.add(small_transfer, None)
        processor.process_all()
        assert small_transfer.status is TransactionStatus.SUCCESS

        large_transfer = make_transaction(amount=Decimal("1000"))
        queue.add(large_transfer, None)
        processor.process_all()

        assert large_transfer.status is TransactionStatus.SUCCESS
        events = audit_log.find(transaction_id=large_transfer.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        assert events[1].to_dict()["details"]["risk_score"] == "2"
        assert events[1].to_dict()["details"]["risk_reasons"] == "Large transfer amount"
        assert sender.get_balance == Decimal("980")
        assert recipient.get_balance == Decimal("1040")

    @pytest.mark.parametrize("transaction_type", list(TransactionType))
    @pytest.mark.parametrize("known_client", [True, False], ids=["known", "unknown"])
    def test_night_operation_is_blocked_and_audited_without_changing_balances(
        self,
        bank: Bank,
        sender: BankAccount,
        recipient: BankAccount,
        sender_client: Client,
        recipient_client: Client,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        make_transaction: Callable[..., Transaction],
        transaction_type: TransactionType,
        known_client: bool,
    ) -> None:
        night = processing_time.replace(hour=2)
        processor = TransactionProcessor(
            bank if known_client else Bank([], [sender, recipient]),
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: night,
            currency_converter=CurrencyConverter(),
        )
        transaction = make_transaction(transaction_type)
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.BLOCKED
        new_recipient = known_client and transaction_type == TransactionType.TRANSFER
        expected_reason = (
            "New recipient; Night operation" if new_recipient else "Night operation"
        )
        assert transaction.get_error_message == expected_reason
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        events = audit_log.get_events()
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_BLOCKED,
        ]
        initiator = (
            recipient_client
            if transaction_type == TransactionType.DEPOSIT
            else sender_client
        )
        expected_client_id = str(initiator.id) if known_client else None
        assert all(event.get_client_id == expected_client_id for event in events)
        assert all(
            event.get_transaction_id == str(transaction.get_id) for event in events
        )
        for event in events[1:]:
            details = event.to_dict()["details"]
            assert details["risk_score"] == ("2" if new_recipient else "1")
            assert details["risk_level"] == "HIGH"
            assert details["risk_reasons"] == expected_reason
            assert details["has_blocking_rules"] == "True"
            assert details["attempt_number"] == "1"
            assert event.get_severity is AuditEventSeverity.WARNING
        assert "risk_score" not in events[0].to_dict()["details"]
        assert "Night operation" in events[-1].to_dict()["message"]
        assert audit_log.find(min_severity=AuditEventSeverity.WARNING) == events[1:]

        processor.process_next(transaction)
        processor.process_all()

        assert transaction.retry_count == 1
        assert audit_log.get_events() == events
        assert queue.take_ready(night + timedelta(days=1)) is None
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    @pytest.mark.parametrize(
        ("amount", "previous_count", "reason"),
        [
            pytest.param("1000", 0, "Large transfer amount", id="large-amount"),
            pytest.param("20", 4, "Frequent operations", id="frequency"),
        ],
    )
    def test_medium_risk_is_audited_and_transfer_succeeds(
        self,
        processor: TransactionProcessor,
        sender: BankAccount,
        recipient: BankAccount,
        sender_client: Client,
        queue: TransactionQueue,
        audit_log: AuditLog,
        record_previous_transactions: Callable[..., None],
        make_transaction: Callable[..., Transaction],
        amount: str,
        previous_count: int,
        reason: str,
    ) -> None:
        sender.deposit(Decimal("1900"), Currency.USD)
        record_previous_transactions(str(sender_client.id), previous_count)
        transaction = make_transaction(amount=Decimal(amount))
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal("2000") - Decimal(amount)
        assert recipient.get_balance == Decimal("20") + Decimal(amount)
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        risk_event = events[1]
        details = risk_event.to_dict()["details"]
        assert details["risk_score"] == "2"
        assert details["risk_level"] == "MEDIUM"
        assert details["risk_reasons"] == reason
        assert details["has_blocking_rules"] == "False"
        assert risk_event.get_severity is AuditEventSeverity.WARNING
        assert risk_event.get_client_id == str(sender_client.id)
        assert details["sender_account_number"] == sender.account_number
        assert details["recipient_account_number"] == recipient.account_number
        assert "risk_score" not in events[0].to_dict()["details"]

    def test_high_score_blocks_current_fifth_transaction_and_survives_csv(
        self,
        processor: TransactionProcessor,
        sender: BankAccount,
        recipient: BankAccount,
        sender_client: Client,
        queue: TransactionQueue,
        audit_log: AuditLog,
        record_previous_transactions: Callable[..., None],
        make_transaction: Callable[..., Transaction],
    ) -> None:
        sender.deposit(Decimal("1900"), Currency.USD)
        record_previous_transactions(str(sender_client.id))
        transaction = make_transaction(amount=Decimal("1000"))
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.BLOCKED
        assert sender.get_balance == Decimal("2000")
        assert recipient.get_balance == Decimal("20")
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_BLOCKED,
        ]
        for event in events[1:]:
            details = event.to_dict()["details"]
            assert details["risk_score"] == "4"
            assert details["risk_level"] == "HIGH"
            assert details["has_blocking_rules"] == "False"
            assert (
                details["risk_reasons"] == "Frequent operations; Large transfer amount"
            )
            assert event.get_severity is AuditEventSeverity.WARNING
        assert (
            transaction.get_error_message
            == events[-1].to_dict()["details"]["risk_reasons"]
        )
        expected = [event.to_dict() for event in events]

        audit_log.save_events()
        audit_log.load_events()

        assert [
            event.to_dict()
            for event in audit_log.find(transaction_id=transaction.get_id)
        ] == expected

    @pytest.mark.parametrize("amount", ["20", "1000"], ids=["low", "medium"])
    def test_unknown_client_skips_other_clients_history_but_checks_amount(
        self,
        sender: BankAccount,
        recipient: BankAccount,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        record_previous_transactions: Callable[..., None],
        make_transaction: Callable[..., Transaction],
        amount: str,
    ) -> None:
        sender.deposit(Decimal("1900"), Currency.USD)
        record_previous_transactions("other-client", count=6)
        processor = TransactionProcessor(
            Bank([], [sender, recipient]),
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: processing_time,
            currency_converter=CurrencyConverter(),
        )
        transaction = make_transaction(amount=Decimal(amount))
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal("2000") - Decimal(amount)
        assert recipient.get_balance == Decimal("20") + Decimal(amount)
        events = audit_log.find(transaction_id=transaction.get_id)
        expected_types = [AuditEventType.TRANSACTION_STARTED]
        if amount == "1000":
            expected_types.append(AuditEventType.RISK_DETECTED)
            details = events[1].to_dict()["details"]
            assert details["risk_score"] == "2"
            assert details["risk_level"] == "MEDIUM"
            assert details["risk_reasons"] == "Large transfer amount"
        expected_types.append(AuditEventType.TRANSACTION_SUCCEEDED)
        assert [event.get_event_type for event in events] == expected_types
        assert all(event.get_client_id is None for event in events)
        expected = [event.to_dict() for event in events]

        audit_log.save_events()
        audit_log.load_events()

        assert [
            event.to_dict()
            for event in audit_log.find(transaction_id=transaction.get_id)
        ] == expected

    def test_risk_uses_start_event_time_at_night_boundary(
        self,
        bank: Bank,
        sender: BankAccount,
        recipient: BankAccount,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        make_transaction: Callable[..., Transaction],
        known_recipient_history: None,
    ) -> None:
        started_at = processing_time.replace(hour=4, minute=59, second=59)
        detected_at = started_at + timedelta(seconds=1)
        blocked_at = detected_at + timedelta(seconds=1)
        times = iter([started_at, detected_at, blocked_at])
        processor = TransactionProcessor(
            bank,
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: next(times),
            currency_converter=CurrencyConverter(),
        )
        transaction = make_transaction()
        transaction.status = TransactionStatus.PROCESSING

        processor.process_next(transaction)

        assert transaction.status is TransactionStatus.BLOCKED
        assert transaction.get_error_message == "Night operation"
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        assert [
            event.get_timestamp
            for event in audit_log.find(transaction_id=transaction.get_id)
        ] == [
            started_at,
            detected_at,
            blocked_at,
        ]

    def test_retry_is_assessed_without_counting_a_new_transaction(
        self,
        processor: TransactionProcessor,
        sender: BankAccount,
        sender_client: Client,
        queue: TransactionQueue,
        audit_log: AuditLog,
        processing_time: datetime,
        record_previous_transactions: Callable[..., None],
        make_transaction: Callable[..., Transaction],
    ) -> None:
        sender.deposit(Decimal("1900"), Currency.USD)
        record_previous_transactions(str(sender_client.id))
        transaction = make_transaction(amount=Decimal("1000"))
        audit_log.record_event(
            event_type=AuditEventType.TRANSACTION_STARTED,
            event_severity=AuditEventSeverity.INFO,
            message="Original attempt started",
            details={"attempt_number": "1"},
            client_id=str(sender_client.id),
            transaction_id=str(transaction.get_id),
            timestamp=processing_time - timedelta(minutes=2),
        )
        queue.add(transaction, None)
        assert queue.take_ready(processing_time) is transaction
        transaction.increment_retry_count()
        queue.schedule_retry(transaction.get_id, processing_time)

        processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert transaction.retry_count == 2
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_RETRY_STARTED,
            AuditEventType.RISK_DETECTED,
            AuditEventType.TRANSACTION_SUCCEEDED,
        ]
        assert events[2].to_dict()["details"]["risk_score"] == "2"
        assert events[2].to_dict()["details"]["risk_reasons"] == "Large transfer amount"
        assert all(
            event.to_dict()["details"]["attempt_number"] == "2" for event in events[1:]
        )

    def test_analyzer_error_is_audited_and_propagated_before_balance_changes(
        self,
        processor: TransactionProcessor,
        sender: BankAccount,
        recipient: BankAccount,
        queue: TransactionQueue,
        audit_log: AuditLog,
        risk_analyser: RiskAnalyzer,
        make_transaction: Callable[..., Transaction],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        error = RuntimeError("Risk analysis failed")

        def fail_analysis(*args: Any, **kwargs: Any) -> None:
            raise error

        monkeypatch.setattr(risk_analyser, "analyze", fail_analysis)
        transaction = make_transaction()
        queue.add(transaction, None)

        with pytest.raises(RuntimeError) as exc_info:
            processor.process_all()

        assert exc_info.value is error
        assert transaction.status is TransactionStatus.FAILED
        assert transaction.get_error_message == str(error)
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")
        events = audit_log.find(transaction_id=transaction.get_id)
        assert [event.get_event_type for event in events] == [
            AuditEventType.TRANSACTION_STARTED,
            AuditEventType.TRANSACTION_FAILED,
        ]
        assert events[-1].get_severity is AuditEventSeverity.ERROR
        assert events[-1].to_dict()["details"]["error_message"] == str(error)


class TestTransactionProcessor:
    @pytest.mark.parametrize(
        ("transaction_type", "sender_balance", "recipient_balance"),
        [
            pytest.param(TransactionType.TRANSFER, "80", "40", id="transfer"),
            pytest.param(TransactionType.WITHDRAW, "80", "20", id="withdraw"),
            pytest.param(TransactionType.DEPOSIT, "100", "40", id="deposit"),
        ],
    )
    def test_successful_operation(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        transaction_type: TransactionType,
        sender_balance: str,
        recipient_balance: str,
    ) -> None:
        transaction = make_transaction(transaction_type)
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.SUCCESS
        assert transaction.get_error_message == ""
        assert sender.get_balance == Decimal(sender_balance)
        assert recipient.get_balance == Decimal(recipient_balance)

    @pytest.mark.parametrize(
        ("transaction_type", "operation"),
        [
            pytest.param(TransactionType.TRANSFER, "withdraw", id="transfer-debit"),
            pytest.param(TransactionType.TRANSFER, "deposit", id="transfer-credit"),
            pytest.param(TransactionType.WITHDRAW, "withdraw", id="withdraw"),
            pytest.param(TransactionType.DEPOSIT, "deposit", id="deposit"),
        ],
    )
    @pytest.mark.parametrize("after_change", [False, True], ids=["before", "after"])
    def test_unexpected_error_rolls_back_records_failure_and_propagates(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        transaction_type: TransactionType,
        operation: str,
        after_change: bool,
    ) -> None:
        error = RuntimeError("Unexpected account operation failure")
        account = sender if operation == "withdraw" else recipient
        fail_operation(account, operation, error, after_change=after_change)
        transaction = make_transaction(transaction_type)
        queue.add(transaction, None)

        with pytest.raises(RuntimeError) as exc_info:
            processor.process_all()

        assert exc_info.value is error
        assert transaction.status is TransactionStatus.FAILED
        assert str(error) in transaction.get_error_message
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    @pytest.mark.parametrize(
        ("transaction_type", "operation"),
        [
            pytest.param(TransactionType.TRANSFER, "deposit", id="transfer"),
            pytest.param(TransactionType.WITHDRAW, "withdraw", id="withdraw"),
            pytest.param(TransactionType.DEPOSIT, "deposit", id="deposit"),
        ],
    )
    def test_account_error_after_balance_change_rolls_back(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        transaction_type: TransactionType,
        operation: str,
    ) -> None:
        error = InvalidOperationError("Account rejected the operation")
        account = sender if operation == "withdraw" else recipient
        fail_operation(account, operation, error)
        transaction = make_transaction(transaction_type)
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert str(error) in transaction.get_error_message
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    @pytest.mark.parametrize(
        "error_type",
        [InvalidOperationError, RuntimeError],
        ids=["expected", "unexpected"],
    )
    def test_queue_behavior_after_failure(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        fail_operation: Callable[..., None],
        error_type: type[Exception],
    ) -> None:
        error = error_type("Recipient credit failed")
        fail_operation(recipient, "deposit", error)
        failed = make_transaction()
        following = make_transaction(TransactionType.WITHDRAW)
        queue.add(failed, None)
        queue.add(following, None)

        if error_type is RuntimeError:
            with pytest.raises(RuntimeError) as exc_info:
                processor.process_all()

            assert exc_info.value is error
            assert failed.status is TransactionStatus.FAILED
            assert str(error) in failed.get_error_message
            assert following.status is TransactionStatus.PENDING
            assert sender.get_balance == Decimal("100")
            assert recipient.get_balance == Decimal("20")

            # Следующий запуск выполняет оставшуюся операцию из той же очереди.
            processor.process_all()
        else:
            processor.process_all()

        assert failed.status is TransactionStatus.FAILED
        assert str(error) in failed.get_error_message
        assert following.status is TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal("80")
        assert recipient.get_balance == Decimal("20")

    @pytest.mark.parametrize(
        ("recipient_status", "currency", "amount"),
        [
            pytest.param(AccountStatus.FROZEN, Currency.USD, "20", id="frozen"),
            pytest.param(AccountStatus.CLOSED, Currency.USD, "20", id="closed"),
            pytest.param(AccountStatus.ACTIVE, Currency.EUR, "20", id="wrong-currency"),
            pytest.param(AccountStatus.ACTIVE, Currency.USD, "150", id="insufficient"),
        ],
    )
    def test_rejected_transfer_preserves_balances(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        recipient_status: AccountStatus,
        currency: Currency,
        amount: str,
    ) -> None:
        recipient.account_status = recipient_status
        transaction = make_transaction(amount=Decimal(amount), currency=currency)
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert transaction.get_error_message
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    def test_failed_transfer_does_not_restore_an_older_snapshot(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        successful = make_transaction()
        queue.add(successful, None)
        processor.process_all()
        assert successful.status is TransactionStatus.SUCCESS
        assert sender.get_balance == Decimal("80")
        assert recipient.get_balance == Decimal("40")

        recipient.account_status = AccountStatus.FROZEN
        rejected = make_transaction()
        queue.add(rejected, None)

        processor.process_all()

        assert rejected.status is TransactionStatus.FAILED
        assert rejected.get_error_message
        assert sender.get_balance == Decimal("80")
        assert recipient.get_balance == Decimal("40")

    @pytest.mark.parametrize(
        ("transaction_type", "amount"),
        [
            pytest.param(TransactionType.WITHDRAW, "150", id="insufficient-funds"),
            pytest.param(TransactionType.DEPOSIT, "-10", id="negative-deposit"),
        ],
    )
    def test_rejected_operation_does_not_reset_balance(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
        transaction_type: TransactionType,
        amount: str,
    ) -> None:
        transaction = make_transaction(transaction_type, amount=Decimal(amount))
        queue.add(transaction, None)

        processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert transaction.get_error_message
        assert sender.get_balance == Decimal("100")
        assert recipient.get_balance == Decimal("20")

    @pytest.mark.parametrize("overdrawn", [False, True], ids=["positive", "negative"])
    @pytest.mark.parametrize(
        "error_type",
        [InvalidOperationError, RuntimeError],
        ids=["expected", "unexpected"],
    )
    def test_transfer_rollback_restores_premium_balance_and_fee(
        self,
        queue: TransactionQueue,
        audit_log: AuditLog,
        recipient: BankAccount,
        make_premium_account: Callable[..., PremiumAccount],
        fail_operation: Callable[..., None],
        risk_analyser: RiskAnalyzer,
        processing_time: datetime,
        overdrawn: bool,
        error_type: type[Exception],
    ) -> None:
        sender = make_premium_account(
            balance=Decimal("100"),
            withdrawal_limit=Decimal("1000"),
            overdraft_limit=Decimal("100"),
            withdrawal_fee=Decimal("5"),
        )
        if overdrawn:
            sender.withdraw(Decimal("120"), Currency.USD)
        balance_before = Decimal("-25") if overdrawn else Decimal("100")
        assert sender.get_balance == balance_before

        error = error_type("Credit failed after premium debit")
        fail_operation(recipient, "deposit", error)
        processor = TransactionProcessor(
            Bank([], [sender, recipient]),
            queue,
            audit_log,
            risk_analyser=risk_analyser,
            clock=lambda: processing_time,
            currency_converter=CurrencyConverter(),
        )
        transaction = Transaction(
            transaction_type=TransactionType.TRANSFER,
            amount=Decimal("20"),
            currency=Currency.USD,
            acceptor_account_number=sender.account_number,
            recipient_account_number=recipient.account_number,
        )
        queue.add(transaction, None)

        if error_type is RuntimeError:
            with pytest.raises(RuntimeError) as exc_info:
                processor.process_all()
            assert exc_info.value is error
        else:
            processor.process_all()

        assert transaction.status is TransactionStatus.FAILED
        assert str(error) in transaction.get_error_message
        assert sender.get_balance == balance_before
        assert recipient.get_balance == Decimal("20")

    def test_process_all_executes_ten_transfers_once(
        self,
        processor: TransactionProcessor,
        queue: TransactionQueue,
        sender: BankAccount,
        recipient: BankAccount,
        make_transaction: Callable[..., Transaction],
    ) -> None:
        transactions = [make_transaction(amount=Decimal("10")) for _ in range(10)]
        for transaction in transactions:
            queue.add(transaction, None)

        processor.process_all()

        assert all(item.status is TransactionStatus.SUCCESS for item in transactions)
        assert all(item.get_error_message == "" for item in transactions)
        assert sender.get_balance == Decimal("0")
        assert recipient.get_balance == Decimal("120")

        processor.process_all()

        assert sender.get_balance == Decimal("0")
        assert recipient.get_balance == Decimal("120")
