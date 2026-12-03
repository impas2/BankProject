"""День 6. Демонстрация BankProject на учебных данных."""

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from models.account.abstract_account import AccountStatus, Person
from models.account.bank_account import BankAccount
from models.account.investment_account import InvestmentAccount
from models.account.premium_account import PremiumAccount
from models.account.savings_account import SavingsAccount
from models.audit.audit_event import AuditEventType
from models.audit.audit_log import AuditLog
from models.audit.audit_reporter import AuditReporter
from models.bank import Bank
from models.client.client import Client
from models.common.bank_time import BANK_TIMEZONE
from models.common.currency import Currency
from models.common.currency_converter import CurrencyConverter
from models.compliance.risk_analyzer import RiskAnalyzer
from models.operations.operations_error import TemporaryTransactionError
from models.operations.transaction import (
    Transaction,
    TransactionPriority,
    TransactionType,
)
from models.operations.transaction_processor import TransactionProcessor
from models.operations.transaction_queue import TransactionQueue

DEMO_START = datetime(2026, 1, 15, 12, tzinfo=BANK_TIMEZONE)
FREEZE_AT = DEMO_START + timedelta(hours=1)
CLIENT_NAMES = (
    "Анна Орлова",
    "Борис Волков",
    "Вера Смирнова",
    "Глеб Соколов",
    "Дарья Морозова",
    "Егор Лебедев",
)


class PartnerDemoAccount(BankAccount):
    """Имитирует однократный сбой после изменения баланса получателя."""

    _fail_next_credit = True

    def deposit(self, amount: Decimal, currency: Currency) -> None:
        super().deposit(amount, currency)
        if self._fail_next_credit:
            self._fail_next_credit = False
            raise TemporaryTransactionError("Демо: временный сбой банка получателя")


@dataclass(frozen=True)
class PlannedOperation:
    time: datetime
    description: str
    transaction: Transaction


def build_bank() -> tuple[Bank, list[Client], list[tuple[BankAccount, BankAccount]]]:
    clients = []
    account_pairs = []
    for index, name in enumerate(CLIENT_NAMES, start=1):
        person = Person(name, 31, "Учебный город", "1995-01-01")
        current = BankAccount(
            person,
            None,
            Currency.USD,
            account_number=f"USD-{index:04d}",
            balance=Decimal(500 + index * 500),
        )
        reserve_args = (person, None, Currency.EUR, f"EUR-{index:04d}")
        if index == 1:
            reserve = SavingsAccount(*reserve_args, min_balance=Decimal("100"))
        elif index == 2:
            reserve = PremiumAccount(
                *reserve_args,
                withdrawal_limit=Decimal("100"),
                withdrawal_fee=Decimal("1"),
            )
        elif index == 3:
            reserve = InvestmentAccount(*reserve_args)
        else:
            reserve = BankAccount(*reserve_args)
        reserve.deposit(Decimal("200"), reserve.currency)
        clients.append(
            Client(person, [current.account_number, reserve.account_number], [], "demo")
        )
        account_pairs.append((current, reserve))

    return (
        Bank(clients, [account for pair in account_pairs for account in pair]),
        clients,
        account_pairs,
    )


def plan_operations(
    account_pairs: list[tuple[BankAccount, BankAccount]], partner_account: BankAccount
) -> list[PlannedOperation]:
    operations: list[PlannedOperation] = []

    def add(
        description: str,
        transaction_type: TransactionType,
        amount: str,
        currency: Currency,
        *,
        sender: str = "",
        recipient: str = "",
        recipient_bank_id: str | None = None,
        at: datetime | None = None,
        priority: TransactionPriority = TransactionPriority.MEDIUM,
    ) -> None:
        transaction = Transaction(
            transaction_type,
            Decimal(amount),
            currency,
            recipient,
            sender,
            transaction_priority=priority,
            recipient_bank_id=recipient_bank_id,
        )
        scheduled_at = at or DEMO_START + timedelta(minutes=2 * len(operations))
        operations.append(PlannedOperation(scheduled_at, description, transaction))

    usd, eur = Currency.USD, Currency.EUR
    deposit = TransactionType.DEPOSIT
    withdraw = TransactionType.WITHDRAW
    transfer = TransactionType.TRANSFER
    for index, (current, reserve) in enumerate(account_pairs):
        next_account = account_pairs[(index + 1) % len(account_pairs)][0]
        current_number = current.account_number
        reserve_number = reserve.account_number
        add("Пополнение", deposit, "100", usd, recipient=current_number)
        add(
            "Снятие",
            withdraw,
            "25",
            usd,
            sender=current_number,
            at=DEMO_START if index == 0 else None,
            priority=TransactionPriority.HIGH,
        )
        add(
            "Перевод внутри банка",
            transfer,
            "40",
            usd,
            sender=current_number,
            recipient=next_account.account_number,
        )
        add(
            "Перевод с конвертацией",
            transfer,
            "20",
            usd,
            sender=current_number,
            recipient=reserve_number,
        )
        add(
            "Снятие с дополнительного счёта", withdraw, "15", eur, sender=reserve_number
        )

    sender = account_pairs[0][0].account_number
    add(
        "Снятие с замороженного счёта",
        withdraw,
        "10",
        eur,
        sender=account_pairs[-1][1].account_number,
        at=FREEZE_AT,
    )
    add("Отрицательная сумма", withdraw, "-25", usd, sender=sender)
    add("Недостаточно средств", withdraw, "15000", usd, sender=sender)
    add("Неизвестный счёт", transfer, "15", usd, sender=sender, recipient="missing")
    add(
        "Внешний перевод с повтором",
        transfer,
        "75",
        usd,
        sender=sender,
        recipient=partner_account.account_number,
        recipient_bank_id="partner",
    )
    add(
        "Крупный перевод новому получателю",
        transfer,
        "1200",
        usd,
        sender=sender,
        recipient=account_pairs[2][0].account_number,
    )
    add(
        "Ночное пополнение",
        deposit,
        "10",
        usd,
        recipient=sender,
        at=(DEMO_START + timedelta(days=1)).replace(hour=2),
    )
    return operations


def show_client(
    bank: Bank, client: Client, audit_log: AuditLog, operations: list[PlannedOperation]
) -> None:
    print(f"\nСчета клиента: {client.person.name}")
    for number in client.get_accounts:
        account = bank.search_accounts_by_num(number)
        if account is not None:
            print(
                f"  {number} {account.type.name} {account.account_status.name}"
                f" — {account.get_balance:.2f} {account.currency.name}"
            )

    print(f"\nИстория клиента: {client.person.name}")
    client_id = str(client.id)
    related_ids = {
        event.get_transaction_id
        for event in audit_log.get_events()
        if event.get_client_id == client_id
        or event.to_dict()["details"].get("recipient_client_id") == client_id
    }
    for number, operation in enumerate(operations, start=1):
        transaction = operation.transaction
        if str(transaction.get_id) in related_ids:
            print(
                f"  #{number:02d} {operation.description}"
                f" — {transaction.get_amount:.2f} {transaction.get_currency.name},"
                f" {transaction.status.name}"
            )


def run_demo(client_number: int, audit_file: Path | None) -> None:
    bank, clients, account_pairs = build_bank()
    print(f"Клиенты: {len(clients)}, счета: {sum(len(pair) for pair in account_pairs)}")
    partner_person = Person("Мария Белова", 31, "Учебный город", "1995-01-01")
    partner_account = PartnerDemoAccount(
        partner_person, None, Currency.EUR, account_number="PARTNER-0001"
    )
    partner_client = Client(
        partner_person, [partner_account.account_number], [], "demo"
    )
    partner_bank = Bank([partner_client], [partner_account])
    operations = plan_operations(account_pairs, partner_account)

    queue = TransactionQueue()
    audit_log = AuditLog(str(audit_file) if audit_file else "day6-audit.csv")
    now = DEMO_START
    processor = TransactionProcessor(
        bank,
        queue,
        audit_log,
        clock=lambda: now,
        risk_analyser=RiskAnalyzer(),
        currency_converter=CurrencyConverter(),
        external_banks={"partner": partner_bank},
    )
    numbers = {}
    for number, operation in enumerate(operations, start=1):
        transaction = operation.transaction
        queue.add(transaction, operation.time)
        numbers[str(transaction.get_id)] = number
        print(
            f"ОЧЕРЕДЬ #{number:02d} {operation.time:%d.%m %H:%M}"
            f" {transaction.get_priority.name} {operation.description}"
            f" — {transaction.get_amount:.2f} {transaction.get_currency.name}"
        )

    for now in sorted({operation.time for operation in operations}):
        if now == FREEZE_AT:
            account_pairs[-1][1].account_status = AccountStatus.FROZEN
        processor.process_all()

    print("\nИсполнение и отклонения")
    events = audit_log.get_events()
    for event in events:
        data = event.to_dict()
        number = numbers[data["transaction_id"]]
        details = data["details"]
        commission = ""
        if event.get_event_type is AuditEventType.TRANSACTION_SUCCEEDED and details.get(
            "recipient_bank_id"
        ):
            commission = (
                f" (комиссия {details['commission_amount']} {details['currency']})"
            )
        print(
            f"  {event.get_timestamp:%d.%m %H:%M:%S} #{number:02d}"
            f" {event.get_event_type.value} — {data['message']}{commission}"
        )

    show_client(bank, clients[client_number - 1], audit_log, operations)
    reporter = AuditReporter(audit_log)
    report_end = now + timedelta(seconds=1)
    print("\nПодозрительные операции")
    for row in reporter.get_suspicious_operations(DEMO_START, report_end):
        reasons = ", ".join(row.causes)
        print(
            f"  #{numbers[row.transaction_id]:02d} {row.risk_level_max.name}"
            f" {row.operation_result} — {reasons}"
        )

    print("\nТоп-3 клиентов по балансу в USD")
    names = {client.id: client.person.name for client in clients}
    ranking = bank.get_clients_ranking(Currency.USD)
    for rank, (client_id, balance) in enumerate(list(ranking.items())[:3], start=1):
        print(f"  {rank}. {names[client_id]} — {balance:.2f} USD")

    print(f"\nСтатистика транзакций (всего: {len(operations)})")
    totals = Counter(operation.transaction.status.name for operation in operations)
    for status, count in sorted(totals.items()):
        print(f"  {status}: {count}")
    retries = sum(
        event.get_event_type is AuditEventType.TRANSACTION_RETRY_SCHEDULED
        for event in events
    )
    print(f"  Запланировано повторов: {retries}")
    errors = reporter.get_error_statistics(DEMO_START, report_end)
    for error_type, count in sorted(errors.errors_by_type.items()):
        print(f"  {error_type}: {count}")

    print("\nОбщий баланс активных счетов (по валютам)")
    for currency, balance in bank.get_total_balance().items():
        print(f"  {currency.name}: {balance:.2f}")
    if audit_file is not None:
        audit_log.save_events()
        print(f"\nАудит сохранён в {audit_file}")


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--client",
        type=int,
        choices=range(1, len(CLIENT_NAMES) + 1),
        default=1,
        help="номер клиента для просмотра счетов и истории",
    )
    parser.add_argument(
        "--audit-file", type=Path, help="путь для экспорта аудита в CSV"
    )
    args = parser.parse_args()
    run_demo(args.client, args.audit_file)


if __name__ == "__main__":
    main()
