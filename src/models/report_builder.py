import csv
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from models.audit.audit_event import AuditEventType
from models.audit.audit_log import AuditLog
from models.audit.audit_reporter import AuditReporter
from models.bank import Bank
from models.common.bank_time import to_bank_time


@dataclass
class Report:
    title: str
    columns: tuple[str, ...]
    rows: list[dict[str, str]]


class ReportBuilder:
    def __init__(self, bank: Bank, audit_log: AuditLog) -> None:
        self._bank = bank
        self._audit_log = audit_log
        self._audit_reporter = AuditReporter(audit_log)

    def build_client_report(self, client_id: str | UUID) -> Report:
        client = self._bank.search_client(str(client_id))
        if client is None:
            raise ValueError(f"Клиент не найден: {client_id}")

        rows = []
        for account_number in client.get_accounts:
            account = self._bank.search_accounts_by_num(account_number)
            if account is not None:
                rows.append(
                    {
                        "account_number": account_number,
                        "currency": account.currency.name,
                        "balance": str(account.get_balance),
                    }
                )
        return Report(
            f"Счета клиента: {client.person.name}",
            ("account_number", "currency", "balance"),
            rows,
        )

    def build_bank_report(self) -> Report:
        totals = self._bank.get_total_balance()
        return Report(
            "Баланс активных счетов банка",
            ("currency", "balance"),
            [
                {"currency": currency.name, "balance": str(totals[currency])}
                for currency in sorted(totals, key=lambda item: item.name)
            ],
        )

    def build_risk_report(self, from_time: datetime, to_time: datetime) -> Report:
        operations = self._audit_reporter.get_suspicious_operations(from_time, to_time)
        return Report(
            "Подозрительные операции",
            ("transaction_id", "risk_level", "reason", "status"),
            [
                {
                    "transaction_id": operation.transaction_id,
                    "risk_level": operation.risk_level_max.name,
                    "reason": "; ".join(operation.causes),
                    "status": operation.operation_result,
                }
                for operation in operations
            ],
        )

    def format_text(self, report: Report) -> str:
        lines = [report.title, " | ".join(report.columns)]
        for row in report.rows:
            lines.append(" | ".join(row[column] for column in report.columns))
        return "\n".join(lines)

    def export_to_json(self, report: Report, path: str | Path) -> None:
        with Path(path).open("w", encoding="utf-8") as file:
            json.dump(asdict(report), file, ensure_ascii=False, indent=2)
            file.write("\n")

    def export_to_csv(self, report: Report, path: str | Path) -> None:
        with Path(path).open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=report.columns)
            writer.writeheader()
            writer.writerows(report.rows)

    def save_charts(
        self, risk_report: Report, account_id: str | UUID, output_dir: str | Path
    ) -> dict[str, Path]:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        directory = Path(output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        paths = {
            name: directory / f"{name}.png" for name in ("statuses", "risks", "balance")
        }
        statuses = Counter(row["status"] for row in risk_report.rows)
        levels = Counter(row["risk_level"] for row in risk_report.rows)
        balances = self._balance_history(str(account_id))

        figure = Figure(figsize=(7, 4), layout="constrained")
        FigureCanvasAgg(figure)
        axes = figure.add_subplot()

        def show_empty() -> None:
            axes.text(
                0.5,
                0.5,
                "Нет данных",
                ha="center",
                va="center",
                transform=axes.transAxes,
            )

        try:
            axes.set_title("Результаты подозрительных операций")
            if statuses:
                axes.pie(
                    list(statuses.values()), labels=list(statuses), autopct="%1.0f%%"
                )
            else:
                show_empty()
            figure.savefig(paths["statuses"])

            axes.clear()
            axes.set_aspect("auto")
            axes.set_title("Операции по уровням риска")
            axes.set_ylabel("Количество операций")
            if levels:
                axes.bar(list(levels), list(levels.values()))
            else:
                show_empty()
            figure.savefig(paths["risks"])

            axes.clear()
            axes.set_title("История баланса счёта")
            if balances:
                times, amounts, currencies = zip(*balances)
                axes.step(
                    times,
                    [float(amount) for amount in amounts],
                    where="post",
                    marker="o",
                )
                axes.set_ylabel(f"Баланс, {currencies[0]}")
            else:
                show_empty()
            figure.savefig(paths["balance"])
        finally:
            figure.clear()
        return paths

    def _balance_history(self, account_id: str) -> list[tuple[datetime, Decimal, str]]:
        points = []
        for event in self._audit_log.find(
            event_type=AuditEventType.TRANSACTION_SUCCEEDED
        ):
            details = event.to_dict()["details"]
            for role in ("sender", "recipient"):
                if details.get(f"{role}_account_id") != account_id:
                    continue
                balance = details.get(f"{role}_balance_after")
                currency = details.get(f"{role}_currency")
                if balance is not None and currency is not None:
                    points.append(
                        (to_bank_time(event.get_timestamp), Decimal(balance), currency)
                    )
                    break
        return sorted(points, key=lambda point: point[0])
