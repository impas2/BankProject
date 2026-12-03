import uuid
from datetime import datetime
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Optional

from models.common.bank_time import bank_now
from models.common.currency import Currency


class TransactionType(Enum):
    DEPOSIT = "deposit"
    WITHDRAW = "withdraw"
    TRANSFER = "transfer"


class TransactionStatus(Enum):
    CANCELED = "canceled"
    INITIAL = "initial"
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    BLOCKED = "blocked"
    PROCESSING = "processing"


class TransactionPriority(Enum):
    HIGH = 1
    MEDIUM = 2
    LOW = 3


class Transaction:
    def __init__(
        self,
        transaction_type: TransactionType,
        amount: Decimal,
        currency: Currency,
        recipient_account_number: str,
        acceptor_account_number: str,
        commission_amount: Decimal = Decimal(0),
        transaction_priority: TransactionPriority = TransactionPriority.MEDIUM,
        *,
        recipient_bank_id: Optional[str] = None,
    ):
        if recipient_bank_id is not None and (
            transaction_type != TransactionType.TRANSFER
            or not isinstance(recipient_bank_id, str)
            or not recipient_bank_id.strip()
        ):
            raise ValueError(
                "Recipient bank ID must be a non-empty string for a transfer"
            )

        self._id = uuid.uuid4()
        self._transaction_type = transaction_type
        self._amount = amount
        self._currency = currency
        self._commission_amount = commission_amount
        self.timestamps = dict[datetime, TransactionStatus]()
        self._status = TransactionStatus.INITIAL
        self._error_message: str = ""
        self._recipient_account_number = recipient_account_number
        self._recipient_bank_id = recipient_bank_id
        self._acceptor_account_number = acceptor_account_number
        self._priority = transaction_priority
        self._retry_count = 0
        self._retry_max_attempts = 3

    @property
    def retry_count(self) -> int:
        return self._retry_count

    @property
    def retry_max_attempts(self) -> int:
        return self._retry_max_attempts

    def increment_retry_count(self) -> None:
        self._retry_count += 1

    @property
    def get_id(self) -> uuid.UUID:
        return self._id

    @property
    def get_priority(self) -> TransactionPriority:
        return self._priority

    @property
    def get_transaction_type(self) -> TransactionType:
        return self._transaction_type

    @property
    def get_amount(self) -> Decimal:
        return self._amount

    @property
    def get_currency(self) -> Currency:
        return self._currency

    @property
    def get_commission_amount(self) -> Decimal:
        return self._commission_amount

    @property
    def status(self) -> TransactionStatus:
        return self._status

    @status.setter
    def status(self, transaction_status: TransactionStatus) -> None:
        self._status = transaction_status
        self.timestamps[bank_now()] = transaction_status

    @property
    def get_error_message(self) -> str:
        return self._error_message

    @property
    def get_recipient_account_number(self) -> str:
        return self._recipient_account_number

    @property
    def get_recipient_bank_id(self) -> Optional[str]:
        return self._recipient_bank_id

    @property
    def get_acceptor_account_number(self) -> str:
        return self._acceptor_account_number

    @property
    def timestamp(self) -> MappingProxyType[datetime, TransactionStatus]:
        return MappingProxyType(self.timestamps)

    @timestamp.setter
    def timestamp(self, transaction_status: TransactionStatus) -> None:
        current_timestamp = bank_now()
        self.timestamps[current_timestamp] = transaction_status

    def set_transaction_failed(self, error_message: str) -> None:
        self.status = TransactionStatus.FAILED
        self._error_message = error_message

    def set_transaction_blocked(self, blocked_reason) -> None:
        self.status = TransactionStatus.BLOCKED
        self._error_message = blocked_reason

    def set_transaction_success(
        self, *, commission_amount: Optional[Decimal] = None
    ) -> None:
        if commission_amount is not None:
            self._commission_amount = commission_amount
        self.status = TransactionStatus.SUCCESS
