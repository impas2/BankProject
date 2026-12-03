from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Optional

from models.account.account_errors import AccountError, InvalidOperationError
from models.audit.audit_event import AuditEvent, AuditEventSeverity, AuditEventType
from models.audit.audit_log import AuditLog
from models.bank import Bank
from models.bank_errors import (
    AcceptorAccountNotFound,
    BankError,
    RecipientAccountNotFound,
)
from models.common.bank_time import bank_now
from models.compliance.risk_analyzer import RiskAnalyzer
from models.compliance.risk_level import RiskLevel
from models.operations.operations_error import TemporaryTransactionError
from models.operations.transaction import (
    Transaction,
    TransactionStatus,
    TransactionType,
)
from models.operations.transaction_queue import TransactionQueue


class TransactionProcessor:
    def __init__(
        self,
        bank: Bank,
        queue: TransactionQueue,
        audit_log: AuditLog,
        *,
        clock: Callable[[], datetime] = bank_now,
        risk_analyser: RiskAnalyzer,
    ):
        self._queue = queue
        self._bank = bank
        self._audit_log = audit_log
        self._clock = clock
        self._risk_analyser = risk_analyser

    def process_all(self) -> None:
        transaction = self._queue.take_ready(self._clock())
        while transaction is not None:
            self.process_next(transaction)
            transaction = self._queue.take_ready(self._clock())

    def process_next(self, processing_transaction: Transaction) -> None:
        if processing_transaction.status != TransactionStatus.PROCESSING:
            return
        processing_transaction.increment_retry_count()
        client_id, details = self._audit_context(processing_transaction)
        is_retry = processing_transaction.retry_count > 1
        audit_event = self._record_audit_event(
            processing_transaction,
            AuditEventType.TRANSACTION_RETRY_STARTED
            if is_retry
            else AuditEventType.TRANSACTION_STARTED,
            "Transaction retry started" if is_retry else "Transaction started",
            client_id,
            details,
        )

        try:
            assessment = self._risk_analyser.analyze(
                transaction=processing_transaction,
                date_time=audit_event.get_timestamp,
                client_id=client_id,
                history=self._audit_log,
            )
            if assessment.level in (RiskLevel.MEDIUM, RiskLevel.HIGH):
                risk_reason = "; ".join(sorted(assessment.reasons))
                risk_details = {
                    **details,
                    "risk_score": str(assessment.score),
                    "risk_level": assessment.level.name,
                    "risk_reasons": risk_reason,
                    "has_blocking_rules": str(assessment.has_blocking_rules),
                }
                self._record_audit_event(
                    processing_transaction,
                    AuditEventType.RISK_DETECTED,
                    f"Transaction risk detected: {assessment.level.name}",
                    client_id,
                    risk_details,
                )
                if assessment.level == RiskLevel.HIGH:
                    blocked_reason = risk_reason or "High transaction risk"
                    processing_transaction.set_transaction_blocked(blocked_reason)
                    self._record_audit_event(
                        processing_transaction,
                        AuditEventType.TRANSACTION_BLOCKED,
                        f"Transaction blocked: {blocked_reason}",
                        client_id,
                        risk_details,
                    )
                    return
            match processing_transaction.get_transaction_type:
                case TransactionType.TRANSFER:
                    self._make_transfer(processing_transaction)
                case TransactionType.WITHDRAW:
                    self._make_withdraw(processing_transaction)
                case TransactionType.DEPOSIT:
                    self._make_deposit(processing_transaction)
                case _:
                    raise InvalidOperationError("Invalid transaction type")
        except TemporaryTransactionError as error:
            max_attempts = processing_transaction.retry_max_attempts
            if processing_transaction.retry_count >= max_attempts:
                self._record_failure(processing_transaction, error, client_id, details)
                return

            available_at = self._clock() + timedelta(seconds=5)
            self._queue.schedule_retry(processing_transaction.get_id, available_at)
            self._record_audit_event(
                processing_transaction,
                AuditEventType.TRANSACTION_RETRY_SCHEDULED,
                f"Transaction retry scheduled: {error}",
                client_id,
                {
                    **details,
                    "error_type": type(error).__name__,
                    "error_message": str(error),
                    "max_attempts": str(max_attempts),
                    "available_at": available_at.isoformat(),
                },
            )
        except (BankError, AccountError) as error:
            self._record_failure(processing_transaction, error, client_id, details)
        except Exception as error:
            self._record_failure(processing_transaction, error, client_id, details)
            raise
        else:
            processing_transaction.set_transaction_success()
            self._record_audit_event(
                processing_transaction,
                AuditEventType.TRANSACTION_SUCCEEDED,
                "Transaction succeeded",
                client_id,
                details,
            )

    def _audit_context(
        self, transaction: Transaction
    ) -> tuple[Optional[str], dict[str, str]]:
        transaction_type = transaction.get_transaction_type
        sender_number = (
            transaction.get_acceptor_account_number
            if transaction_type != TransactionType.DEPOSIT
            else ""
        )
        recipient_number = (
            transaction.get_recipient_account_number
            if transaction_type != TransactionType.WITHDRAW
            else ""
        )
        sender_client = (
            self._bank.search_client_by_account_number(sender_number)
            if sender_number
            else None
        )
        recipient_client = (
            self._bank.search_client_by_account_number(recipient_number)
            if recipient_number
            else None
        )
        # В текущей модели DEPOSIT — пополнение клиентом собственного счёта.
        client = (
            recipient_client
            if transaction_type == TransactionType.DEPOSIT
            else sender_client
        )
        details = {
            "transaction_type": str(
                getattr(transaction_type, "value", transaction_type)
            ),
            "sender_account_number": sender_number,
            "recipient_account_number": recipient_number,
            "amount": str(transaction.get_amount),
            "commission_amount": str(transaction.get_commission_amount),
            "currency": str(
                getattr(transaction.get_currency, "name", transaction.get_currency)
            ),
            "attempt_number": str(transaction.retry_count),
        }
        if recipient_client is not None:
            details["recipient_client_id"] = str(recipient_client.id)
        return (str(client.id) if client is not None else None), details

    def _record_audit_event(
        self,
        transaction: Transaction,
        event_type: AuditEventType,
        message: str,
        client_id: Optional[str],
        details: dict[str, str],
    ) -> AuditEvent:
        return self._audit_log.record_event(
            event_type=event_type,
            event_severity={
                AuditEventType.TRANSACTION_FAILED: AuditEventSeverity.ERROR,
                AuditEventType.RISK_DETECTED: AuditEventSeverity.WARNING,
                AuditEventType.TRANSACTION_BLOCKED: AuditEventSeverity.WARNING,
                AuditEventType.TRANSACTION_RETRY_SCHEDULED: AuditEventSeverity.WARNING,
            }.get(event_type, AuditEventSeverity.INFO),
            message=message,
            details=details,
            client_id=client_id,
            transaction_id=str(transaction.get_id),
            timestamp=self._clock(),
        )

    def _record_failure(
        self,
        transaction: Transaction,
        error: Exception,
        client_id: Optional[str],
        details: dict[str, str],
    ) -> None:
        transaction.set_transaction_failed(str(error))
        self._record_audit_event(
            transaction,
            AuditEventType.TRANSACTION_FAILED,
            f"Transaction failed: {error}",
            client_id,
            {
                **details,
                "error_type": type(error).__name__,
                "error_message": str(error),
            },
        )

    def _make_transfer(self, transaction: Transaction) -> None:
        acceptor = self._bank.search_accounts_by_num(
            account_number=transaction.get_acceptor_account_number
        )
        recipient = self._bank.search_accounts_by_num(
            account_number=transaction.get_recipient_account_number
        )
        if acceptor is None:
            raise AcceptorAccountNotFound("Acceptor account not found")
        if recipient is None:
            raise RecipientAccountNotFound("Recipient account not found")

        acceptor.validate_account(transaction.get_currency)
        recipient.validate_account(transaction.get_currency)
        acceptor.validate_amount(transaction.get_amount)
        acceptor.validate_amount(transaction.get_commission_amount)
        total_debit = transaction.get_amount + transaction.get_commission_amount
        acceptor.make_snapshot()
        recipient.make_snapshot()
        try:
            acceptor.withdraw(total_debit, transaction.get_currency)
            recipient.deposit(transaction.get_amount, transaction.get_currency)
        except Exception:
            acceptor.return_snapshot()
            recipient.return_snapshot()
            raise

    def _make_withdraw(self, transaction: Transaction) -> None:
        acceptor = self._bank.search_accounts_by_num(
            account_number=transaction.get_acceptor_account_number
        )
        if acceptor is None:
            raise AcceptorAccountNotFound("Acceptor account not found")

        acceptor.validate_account(transaction.get_currency)
        acceptor.make_snapshot()
        try:
            acceptor.withdraw(transaction.get_amount, transaction.get_currency)
        except Exception:
            acceptor.return_snapshot()
            raise

    def _make_deposit(self, transaction: Transaction) -> None:
        recipient = self._bank.search_accounts_by_num(
            account_number=transaction.get_recipient_account_number
        )
        if recipient is None:
            raise RecipientAccountNotFound("Recipient account not found")

        recipient.validate_account(transaction.get_currency)
        recipient.make_snapshot()
        try:
            recipient.deposit(transaction.get_amount, transaction.get_currency)
        except Exception:
            recipient.return_snapshot()
            raise
