from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from models.account.abstract_account import AccountStatus
from models.account.account_errors import InvalidOperationError
from models.account.bank_account import BankAccount
from models.account.premium_account import PremiumAccount
from models.bank import Bank
from models.common.currency import Currency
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
def processor(
    sender: BankAccount, recipient: BankAccount, queue: TransactionQueue
) -> TransactionProcessor:
    return TransactionProcessor(Bank(clients=[], accounts=[sender, recipient]), queue)


@pytest.fixture
def make_transaction(
    sender: BankAccount, recipient: BankAccount
) -> Callable[..., Transaction]:
    def make(
        transaction_type: TransactionType = TransactionType.TRANSFER,
        *,
        amount: Decimal = Decimal("20"),
        currency: Currency = Currency.USD,
    ) -> Transaction:
        return Transaction(
            transaction_type=transaction_type,
            amount=amount,
            currency=currency,
            acceptor_account_number=sender.account_number,
            recipient_account_number=recipient.account_number,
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
        recipient: BankAccount,
        make_premium_account: Callable[..., PremiumAccount],
        fail_operation: Callable[..., None],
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
        processor = TransactionProcessor(Bank([], [sender, recipient]), queue)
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
