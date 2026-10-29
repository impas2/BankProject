import heapq
import uuid
from datetime import datetime
from itertools import count
from typing import Optional

from models.common.bank_time import to_bank_time
from models.operations.operations_error import TransactionStatusError
from models.operations.transaction import Transaction, TransactionStatus


class TransactionQueue:
    def __init__(self):
        self._ready: list[tuple[int, int, Transaction]] = []
        self._scheduled: list[tuple[datetime, int, Transaction]] = []
        self._transactions = dict[uuid.UUID, Transaction]()
        self._counter = count()

    def add(self, transaction: Transaction, time: Optional[datetime]) -> None:
        transaction_id = transaction.get_id
        if transaction_id in self._transactions:
            return

        if transaction.status != TransactionStatus.INITIAL:
            return

        if time is not None:
            time = to_bank_time(time)
        self._transactions[transaction_id] = transaction
        order = next(self._counter)

        transaction.status = TransactionStatus.PENDING

        if time is not None:
            heapq.heappush(self._scheduled, (time, order, transaction))
        else:
            heapq.heappush(
                self._ready, (transaction.get_priority.value, order, transaction)
            )

    def take_ready(self, time: datetime) -> Optional[Transaction]:
        time = to_bank_time(time)

        while self._scheduled and self._scheduled[0][0] <= time:
            _, order, transaction = heapq.heappop(self._scheduled)
            heapq.heappush(
                self._ready, (transaction.get_priority.value, order, transaction)
            )

        if not self._ready:
            return None

        _, _, transaction = heapq.heappop(self._ready)
        while transaction.status == TransactionStatus.CANCELED:
            if not self._ready:
                return None
            _, _, transaction = heapq.heappop(self._ready)

        transaction.status = TransactionStatus.PROCESSING

        return transaction

    def cancel(self, transaction_id: uuid.UUID) -> bool:
        transaction = self._transactions.get(transaction_id)
        if transaction is not None and transaction.status in (
            TransactionStatus.PENDING,
            TransactionStatus.INITIAL,
        ):
            transaction.status = TransactionStatus.CANCELED
            return True
        else:
            return False

    def schedule_retry(self, transaction_id: uuid.UUID, available_at: datetime):
        transaction = self._transactions[transaction_id]
        available_at = to_bank_time(available_at)
        if transaction.status == TransactionStatus.PROCESSING:
            transaction.status = TransactionStatus.PENDING
        else:
            raise TransactionStatusError("Transaction is not in processing state")

        order = next(self._counter)
        heapq.heappush(self._scheduled, (available_at, order, transaction))
