from datetime import datetime

from models.account.account_errors import AccountError, AccountFrozenError, \
    AccountClosedError, InvalidOperationError, InvalidCurrencyError
from models.bank import Bank
from models.bank_errors import AccountNotFound, AcceptorAccountNotFound, \
    RecipientAccountNotFound, BankError
from models.operations.transaction import TransactionType, \
    Transaction, TransactionStatus
from models.operations.transaction_queue import TransactionQueue


class TransactionProcessor:

    def __init__(self, bank: Bank, queue: TransactionQueue):
        self._queue: TransactionQueue = queue
        self._bank: Bank = bank

    def process_all(self) -> None:
        ready_transaction = self._queue.take_ready(datetime.now())
        if ready_transaction is None:
            return

        while ready_transaction is not None:
            self.process_next(ready_transaction)
            ready_transaction = self._queue.take_ready(datetime.now())

    def process_next(self, transaction: Transaction) -> None:
        if transaction.status != TransactionStatus.PROCESSING:
            return
        transaction.increment_retry_count()

        match transaction.get_transaction_type:
            case TransactionType.TRANSFER:
                self._make_transfer(transaction)
            case TransactionType.WITHDRAW:
                self._make_withdraw(transaction)
            case TransactionType.DEPOSIT:
                self._make_deposit(transaction)
            case _:
                transaction.set_transaction_failed("Invalid transaction type")

    def _make_transfer(self, transaction: Transaction) -> None:
        acceptor_acc_number = transaction.get_acceptor_account_number
        recipient_acc_number = transaction.get_recipient_account_number

        acceptor = self._bank.search_accounts_by_num(account_number=acceptor_acc_number)

        recipient = self._bank.search_accounts_by_num(
            account_number=recipient_acc_number)

        try:
            if acceptor is None:
                raise AcceptorAccountNotFound("Acceptor account not found")
            if recipient is None:
                raise RecipientAccountNotFound("Recipient account not found")

            try:
                acceptor.make_snapshot()
                recipient.make_snapshot()

                acceptor.validate_account(transaction.get_currency)
                recipient.validate_account(transaction.get_currency)

                acceptor.withdraw(transaction.get_amount, transaction.get_currency)
                recipient.deposit(transaction.get_amount, transaction.get_currency)
            except Exception as e:
                acceptor.return_snapshot()
                recipient.return_snapshot()
                transaction.set_transaction_failed(">" + str(e) + "")
                raise

        except BankError as e:
            match e:
                case RecipientAccountNotFound():
                    transaction.set_transaction_failed(
                        "Recipient account not found" + ">" + str(e) + "")
                case AcceptorAccountNotFound():
                    transaction.set_transaction_failed(
                        "Acceptor account not found" + ">" + str(e) + "")
                case _:
                    transaction.set_transaction_failed(">" + str(e) + "")
        except AccountError as e:
            match e:
                case AccountFrozenError():
                    transaction.set_transaction_failed(
                        "Account frozen" + ">" + str(e) + "")
                case AccountClosedError():
                    transaction.set_transaction_failed(
                        "Account closed" + ">" + str(e) + "")
                case InvalidCurrencyError():
                    transaction.set_transaction_failed(
                        "Invalid currency" + ">" + str(e) + "")
                case _:
                    transaction.set_transaction_failed(">" + str(e) + "")
        else:
            transaction.set_transaction_success()

    def _make_withdraw(self, transaction: Transaction):
        acceptor_acc_number = transaction.get_acceptor_account_number

        acceptor = self._bank.search_accounts_by_num(account_number=acceptor_acc_number)

        try:
            if acceptor is None:
                raise AcceptorAccountNotFound("Acceptor account not found")

            try:
                acceptor.make_snapshot()

                acceptor.validate_account(transaction.get_currency)

                acceptor.withdraw(transaction.get_amount, transaction.get_currency)
            except Exception as e:
                acceptor.return_snapshot()
                transaction.set_transaction_failed(">" + str(e) + "")
                raise
        except BankError as e:
            match e:
                case AcceptorAccountNotFound():
                    transaction.set_transaction_failed(
                        "Acceptor account not found" + ">" + str(e) + "")
                case _:
                    transaction.set_transaction_failed(">" + str(e) + "")
        except AccountError as e:
            match e:
                case AccountFrozenError():
                    transaction.set_transaction_failed(
                        "Account frozen" + ">" + str(e) + "")
                case AccountClosedError():
                    transaction.set_transaction_failed(
                        "Account closed" + ">" + str(e) + "")
                case InvalidCurrencyError():
                    transaction.set_transaction_failed(
                        "Invalid currency" + ">" + str(e) + "")
                case _:
                    transaction.set_transaction_failed(">" + str(e) + "")

        else:
            transaction.set_transaction_success()

    def _make_deposit(self, transaction: Transaction):
        recipient_acc_number = transaction.get_recipient_account_number

        recipient = self._bank.search_accounts_by_num(
            account_number=recipient_acc_number)

        try:
            if recipient is None:
                raise RecipientAccountNotFound("Recipient account not found")

            try:
                recipient.make_snapshot()

                recipient.validate_account(transaction.get_currency)

                recipient.deposit(transaction.get_amount, transaction.get_currency)
            except Exception as e:
                transaction.set_transaction_failed(">" + str(e) + "")
                recipient.return_snapshot()
                raise
        except BankError as e:
            match e:
                case RecipientAccountNotFound():
                    transaction.set_transaction_failed(
                        "Recipient account not found" + ">" + str(e) + "")
                case _:
                    transaction.set_transaction_failed(">" + str(e) + "")
        except AccountError as e:
            match e:
                case AccountFrozenError():
                    transaction.set_transaction_failed(
                        "Account frozen" + ">" + str(e) + "")
                case AccountClosedError():
                    transaction.set_transaction_failed(
                        "Account closed" + ">" + str(e) + "")
                case InvalidCurrencyError():
                    transaction.set_transaction_failed(
                        "Invalid currency" + ">" + str(e) + "")
                case _:
                    transaction.set_transaction_failed(">" + str(e) + "")

        else:
            transaction.set_transaction_success()
