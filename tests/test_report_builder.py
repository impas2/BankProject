import csv
import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from models.account.abstract_account import AccountStatus, Person
from models.account.bank_account import BankAccount
from models.audit.audit_event import AuditEventSeverity, AuditEventType
from models.audit.audit_log import AuditLog
from models.bank import Bank
from models.client.client import Client
from models.common.bank_time import BANK_TIMEZONE
from models.common.currency import Currency
from models.report_builder import Report, ReportBuilder

REPORT_TIME = datetime(2026, 10, 26, 12, 0, tzinfo=BANK_TIMEZONE)


@pytest.fixture
def report_context(
    tmp_path: Path,
) -> tuple[ReportBuilder, Client, AuditLog, BankAccount]:
    person = Person("Анна Орлова", 30, "Учебный город", "1996-01-01")
    usd = BankAccount(person, None, Currency.USD, "usd-1", balance=Decimal("100.20"))
    eur = BankAccount(person, None, Currency.EUR, "eur-1", balance=Decimal("25.00"))
    frozen = BankAccount(person, None, Currency.USD, "frozen", balance=Decimal("50"))
    frozen.account_status = AccountStatus.FROZEN
    accounts = [usd, eur, frozen]
    client = Client(
        person, [account.account_number for account in accounts], [], "demo"
    )
    audit = AuditLog(str(tmp_path / "audit.csv"))
    return ReportBuilder(Bank([client], accounts), audit), client, audit, usd


def test_client_report_lists_all_owned_accounts(
    report_context: tuple[ReportBuilder, Client, AuditLog, BankAccount],
) -> None:
    builder, client, _, _ = report_context

    report = builder.build_client_report(client.id)

    assert report.rows == [
        {"account_number": "usd-1", "currency": "USD", "balance": "100.20"},
        {"account_number": "eur-1", "currency": "EUR", "balance": "25.00"},
        {"account_number": "frozen", "currency": "USD", "balance": "50"},
    ]


def test_bank_report_exports_active_balances_separately_by_currency(
    report_context: tuple[ReportBuilder, Client, AuditLog, BankAccount], tmp_path: Path
) -> None:
    builder, _, _, _ = report_context
    report = builder.build_bank_report()
    expected = [
        {"currency": "EUR", "balance": "25.00"},
        {"currency": "USD", "balance": "100.20"},
    ]
    json_file = tmp_path / "report.json"
    csv_file = tmp_path / "report.csv"

    builder.export_to_json(report, json_file)
    builder.export_to_csv(report, csv_file)

    assert report.rows == expected
    text_report = builder.format_text(report)
    assert "EUR | 25.00" in text_report
    assert "USD | 100.20" in text_report
    assert json.loads(json_file.read_text(encoding="utf-8"))["rows"] == expected
    with csv_file.open(encoding="utf-8", newline="") as file:
        assert list(csv.DictReader(file)) == expected


def test_risk_report_groups_attempts_and_keeps_final_status(
    report_context: tuple[ReportBuilder, Client, AuditLog, BankAccount], tmp_path: Path
) -> None:
    builder, client, audit, _ = report_context
    transaction_id = uuid4()
    transaction_details = {
        "transaction_type": "transfer",
        "amount": "20",
        "currency": "USD",
        "sender_account_number": "usd-1",
        "recipient_account_number": "other",
    }
    for event_type in (
        AuditEventType.RISK_DETECTED,
        AuditEventType.TRANSACTION_RETRY_SCHEDULED,
        AuditEventType.RISK_DETECTED,
        AuditEventType.TRANSACTION_SUCCEEDED,
    ):
        audit.record_event(
            event_type,
            AuditEventSeverity.INFO,
            event_type.value,
            {
                **transaction_details,
                "risk_level": "MEDIUM",
                "risk_reasons": "Новый получатель, проверка",
            },
            client_id=client.id,
            transaction_id=transaction_id,
            timestamp=REPORT_TIME,
        )

    report = builder.build_risk_report(REPORT_TIME, REPORT_TIME + timedelta(minutes=1))
    csv_file = tmp_path / "risks.csv"
    builder.export_to_csv(report, csv_file)

    assert report.rows == [
        {
            "transaction_id": str(transaction_id),
            "risk_level": "MEDIUM",
            "reason": "Новый получатель, проверка",
            "status": "SUCCESS",
        }
    ]
    with csv_file.open(encoding="utf-8", newline="") as file:
        assert list(csv.DictReader(file)) == report.rows


def test_save_charts_uses_only_successful_balances_of_the_selected_account(
    report_context: tuple[ReportBuilder, Client, AuditLog, BankAccount],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MPLBACKEND", "Agg")
    from matplotlib.axes import Axes
    from matplotlib.image import imread

    builder, _, audit, account = report_context
    later = REPORT_TIME + timedelta(minutes=5)
    for event_type, time, details in (
        (AuditEventType.TRANSACTION_SUCCEEDED, REPORT_TIME, {"amount": "10"}),
        (
            AuditEventType.TRANSACTION_SUCCEEDED,
            later,
            {
                "sender_account_id": str(account.account_id),
                "sender_currency": "USD",
                "sender_balance_after": "79.80",
            },
        ),
        (
            AuditEventType.TRANSACTION_FAILED,
            REPORT_TIME,
            {
                "sender_account_id": str(account.account_id),
                "sender_currency": "USD",
                "sender_balance_after": "60",
            },
        ),
        (
            AuditEventType.TRANSACTION_SUCCEEDED,
            REPORT_TIME,
            {
                "recipient_account_id": str(account.account_id),
                "recipient_currency": "USD",
                "recipient_balance_after": "100",
            },
        ),
        (
            AuditEventType.TRANSACTION_SUCCEEDED,
            REPORT_TIME,
            {
                "recipient_account_number": account.account_number,
                "recipient_account_id": str(uuid4()),
                "recipient_currency": "USD",
                "recipient_balance_after": "200",
            },
        ),
    ):
        audit.record_event(
            event_type,
            AuditEventSeverity.INFO,
            event_type.value,
            details,
            transaction_id=uuid4(),
            timestamp=time,
        )
    risk_report = Report(
        "Подозрительные операции",
        ("risk_level", "status"),
        [{"risk_level": "HIGH", "status": "BLOCKED"}],
    )
    step_calls = []
    original_step = Axes.step

    def record_step(axes, times, balances, **kwargs):
        assert axes.get_aspect() == "auto"
        step_calls.append((list(times), list(balances)))
        return original_step(axes, times, balances, **kwargs)

    monkeypatch.setattr(Axes, "step", record_step)

    paths = builder.save_charts(risk_report, account.account_id, tmp_path / "charts")

    assert step_calls == [([REPORT_TIME, later], [100.0, 79.8])]
    assert set(paths) == {"statuses", "risks", "balance"}
    for name, path in paths.items():
        assert path.name == f"{name}.png"
        assert imread(path).size > 0


def test_empty_reports_can_be_exported_and_plotted(tmp_path: Path) -> None:
    from matplotlib.image import imread

    audit = AuditLog(str(tmp_path / "audit.csv"))
    builder = ReportBuilder(Bank([], []), audit)
    bank_report = builder.build_bank_report()
    csv_file = tmp_path / "bank.csv"
    builder.export_to_csv(bank_report, csv_file)
    risk_report = builder.build_risk_report(
        REPORT_TIME, REPORT_TIME + timedelta(minutes=1)
    )

    paths = builder.save_charts(risk_report, uuid4(), tmp_path / "empty")

    assert csv_file.read_text(encoding="utf-8").splitlines() == ["currency,balance"]
    assert set(paths) == {"statuses", "risks", "balance"}
    assert all(imread(path).size > 0 for path in paths.values())
