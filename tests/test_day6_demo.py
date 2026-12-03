import csv
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from models.audit.audit_event import AuditEventType


def test_day6_cli_demonstrates_bank_and_exports_audit(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "src" / "main.py"
    audit_path = tmp_path / "day6-audit.csv"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(script),
            "--client",
            "2",
            "--audit-file",
            str(audit_path),
        ],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    output = result.stdout
    assert "Клиенты: 6, счета: 12" in output
    assert sum(line.startswith("ОЧЕРЕДЬ ") for line in output.splitlines()) == 37
    assert output.index("#02 transaction_started") < output.index(
        "#01 transaction_started"
    )
    assert "Счета клиента: Борис Волков" in output
    assert "История клиента: Борис Волков" in output
    assert "Подозрительные операции" in output
    assert "HIGH BLOCKED" in output
    assert "Топ-3 клиентов по балансу в USD" in output
    assert "Общий баланс активных счетов" in output

    with audit_path.open(encoding="utf-8", newline="") as file:
        events = list(csv.DictReader(file))
    terminal_types = {
        AuditEventType.TRANSACTION_SUCCEEDED.value: "SUCCESS",
        AuditEventType.TRANSACTION_FAILED.value: "FAILED",
        AuditEventType.TRANSACTION_BLOCKED.value: "BLOCKED",
    }
    terminal_events = [
        event for event in events if event["event_type"] in terminal_types
    ]
    assert (
        len(terminal_events)
        == len({row["transaction_id"] for row in terminal_events})
        == 37
    )
    status_counts = Counter(
        terminal_types[row["event_type"]] for row in terminal_events
    )
    assert status_counts == {"SUCCESS": 31, "FAILED": 4, "BLOCKED": 2}
    for status, count in status_counts.items():
        assert f"{status}: {count}" in output

    retries = [
        row
        for row in events
        if row["event_type"] == AuditEventType.TRANSACTION_RETRY_SCHEDULED.value
    ]
    assert len(retries) == 1
    terminal = next(
        row
        for row in terminal_events
        if row["transaction_id"] == retries[0]["transaction_id"]
    )
    assert terminal["event_type"] == AuditEventType.TRANSACTION_SUCCEEDED.value
    details = json.loads(terminal["details"])
    assert details["recipient_bank_id"] == "partner"
    assert details["commission_amount"] == "0.75"
    assert details["attempt_number"] == "2"
