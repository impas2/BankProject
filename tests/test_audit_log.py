import csv
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from models.audit.audit_event import AuditEvent, AuditEventSeverity, AuditEventType
from models.audit.audit_log import AuditLog

BASE_TIME = datetime(2026, 10, 16, 10)
CSV_FIELDS = (
    "event_id",
    "timestamp",
    "event_type",
    "severity",
    "message",
    "details",
    "client_id",
    "transaction_id",
)


@pytest.fixture
def audit_csv_path(tmp_path: Path) -> Path:
    return tmp_path / "audit.csv"


@pytest.fixture
def audit_log(audit_csv_path: Path) -> AuditLog:
    return AuditLog(file_path=str(audit_csv_path))


@pytest.fixture
def csv_records() -> list[dict[str, Any]]:
    """Эталонные данные не зависят от to_dict() и save_events()."""
    return [
        {
            "event_id": f"00000000-0000-0000-0000-{index:012d}",
            "timestamp": f"2026-10-18T10:0{index}:00.123456+05:00",
            "event_type": event_type,
            "severity": severity,
            "message": f'Событие {index}, "проверка"\nВторая строка',
            "details": {"reason": "Крупная сумма", "amount": "150000.00"},
            "client_id": f"client-{index}",
            "transaction_id": f"tx-{index}",
        }
        for index, (event_type, severity) in enumerate(
            [
                ("transaction_started", 1),
                ("risk_detected", 2),
                ("transaction_failed", 3),
            ],
            start=1,
        )
    ]


@pytest.fixture
def write_audit_csv(
    audit_csv_path: Path,
) -> Callable[[list[dict[str, Any]]], None]:
    """Готовит корректный CSV, чтобы проверять загрузку отдельно от сохранения."""

    def write(records: list[dict[str, Any]]) -> None:
        with audit_csv_path.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for record in records:
                writer.writerow(
                    {
                        **record,
                        "details": json.dumps(record["details"], ensure_ascii=False),
                    }
                )

    return write


@pytest.fixture
def record_event_at(audit_log: AuditLog) -> Callable[..., AuditEvent]:
    """Создаёт событие через публичный метод с заранее заданным временем."""

    def record(
        timestamp: datetime,
        *,
        client_id: Optional[str] = None,
        transaction_id: Optional[str] = None,
        severity: AuditEventSeverity = AuditEventSeverity.INFO,
    ) -> AuditEvent:
        with patch("models.audit.audit_log.datetime", wraps=datetime) as clock:
            clock.now.return_value = timestamp
            return audit_log.record_event(
                event_type=AuditEventType.TRANSACTION_STARTED,
                event_severity=severity,
                message="Проверка фильтрации событий",
                details={},
                client_id=client_id,
                transaction_id=transaction_id,
            )

    return record


@pytest.fixture
def events(record_event_at: Callable[..., AuditEvent]) -> list[AuditEvent]:
    # Два события одной транзакции и события разных клиентов нужны,
    # чтобы обнаружить потерю условий при последовательной фильтрации.
    rows = [
        ("client-1", "tx-1", AuditEventSeverity.INFO),
        ("client-1", "tx-1", AuditEventSeverity.WARNING),
        ("client-2", "tx-2", AuditEventSeverity.ERROR),
        ("client-1", "tx-3", AuditEventSeverity.ERROR),
        ("client-1", "tx-4", AuditEventSeverity.WARNING),
        ("client-3", "tx-5", AuditEventSeverity.INFO),
        (None, None, AuditEventSeverity.INFO),
    ]
    return [
        record_event_at(
            BASE_TIME + timedelta(hours=index),
            client_id=client_id,
            transaction_id=transaction_id,
            severity=severity,
        )
        for index, (client_id, transaction_id, severity) in enumerate(rows)
    ]


class TestAuditLogRecording:
    @pytest.mark.parametrize(
        "timestamp",
        [
            datetime(2026, 10, 24, 12, 0, 0, 123456),
            datetime.fromisoformat("2026-10-24T12:00:00.123456+05:00"),
        ],
    )
    def test_explicit_timestamp_is_preserved_in_memory_and_csv(
        self, audit_log: AuditLog, timestamp: datetime
    ) -> None:
        event = audit_log.record_event(
            AuditEventType.TRANSACTION_STARTED,
            AuditEventSeverity.INFO,
            "Начало",
            {},
            timestamp=timestamp,
        )

        assert event.get_timestamp == timestamp
        audit_log.save_events()
        audit_log.load_events()

        assert (
            audit_log.get_events()[0].get_timestamp.isoformat() == timestamp.isoformat()
        )

    def test_default_time_is_obtained_for_each_call(self, audit_log: AuditLog) -> None:
        first_time = BASE_TIME
        second_time = BASE_TIME + timedelta(seconds=5)
        with patch("models.audit.audit_log.datetime", wraps=datetime) as clock:
            clock.now.side_effect = [first_time, second_time]
            first = audit_log.record_event(
                AuditEventType.TRANSACTION_STARTED,
                AuditEventSeverity.INFO,
                "Начало",
                {},
            )
            second = audit_log.record_event(
                AuditEventType.TRANSACTION_SUCCEEDED,
                AuditEventSeverity.INFO,
                "Успех",
                {},
                timestamp=None,
            )

        assert first.get_timestamp == first_time
        assert second.get_timestamp == second_time

    @pytest.mark.parametrize("timestamp", ["2026-10-24", 123, True, []])
    def test_invalid_timestamp_does_not_append_event(
        self, audit_log: AuditLog, timestamp: Any
    ) -> None:
        with pytest.raises(TypeError, match="Timestamp"):
            audit_log.record_event(
                AuditEventType.TRANSACTION_STARTED,
                AuditEventSeverity.INFO,
                "Начало",
                {},
                timestamp=timestamp,
            )

        assert audit_log.get_events() == []

    @pytest.mark.parametrize(
        ("has_client", "has_transaction"),
        [(True, True), (False, True), (False, False)],
    )
    def test_optional_ids_and_uuid_filters_survive_csv(
        self, audit_log: AuditLog, has_client: bool, has_transaction: bool
    ) -> None:
        client_id = uuid4() if has_client else None
        transaction_id = uuid4() if has_transaction else None
        event = audit_log.record_event(
            AuditEventType.TRANSACTION_STARTED,
            AuditEventSeverity.INFO,
            "Начало",
            {},
            client_id=client_id,
            transaction_id=transaction_id,
        )
        expected = event.to_dict()
        assert expected["client_id"] == (str(client_id) if has_client else None)
        assert expected["transaction_id"] == (
            str(transaction_id) if has_transaction else None
        )

        audit_log.save_events()
        audit_log.load_events()

        found = audit_log.find(client_id=client_id, transaction_id=transaction_id)
        assert len(found) == 1
        assert found[0].to_dict() == expected

    @pytest.mark.parametrize(
        ("event_type", "severity"),
        [
            (AuditEventType.TRANSACTION_RETRY_SCHEDULED, AuditEventSeverity.WARNING),
            (AuditEventType.TRANSACTION_RETRY_STARTED, AuditEventSeverity.INFO),
        ],
    )
    def test_retry_event_preserves_event_time_and_scheduled_time_separately(
        self,
        audit_log: AuditLog,
        event_type: AuditEventType,
        severity: AuditEventSeverity,
    ) -> None:
        timestamp = datetime.fromisoformat("2026-10-24T12:00:01.123456+05:00")
        details = {
            "attempt_number": "1",
            "next_attempt_number": "2",
            "retry_at": "2026-10-24T12:00:06.123456+05:00",
            "error_type": "RetryableTransactionError",
            "error_message": "Сервис временно недоступен",
        }
        event = audit_log.record_event(
            event_type,
            severity,
            "Повтор операции",
            details,
            client_id=uuid4(),
            transaction_id=uuid4(),
            timestamp=timestamp,
        )
        expected = event.to_dict()

        audit_log.save_events()
        audit_log.load_events()

        assert audit_log.get_events()[0].to_dict() == expected


class TestAuditLog:
    def test_record_event_copies_source_details(self, audit_log: AuditLog) -> None:
        details = {"amount": "150000.00", "reason": "Крупная сумма"}
        event = audit_log.record_event(
            event_type=AuditEventType.RISK_DETECTED,
            event_severity=AuditEventSeverity.WARNING,
            message="Проверка сохранённого события",
            details=details,
            client_id="client-1",
            transaction_id="tx-1",
        )

        details["amount"] = "0"
        details["extra"] = "Добавлено после записи"

        assert audit_log.get_events() == [event]
        assert event.to_dict()["details"] == {
            "amount": "150000.00",
            "reason": "Крупная сумма",
        }

    @pytest.mark.parametrize(
        "details",
        [
            pytest.param({}, id="empty-details"),
            pytest.param(
                {"reason": 'Сумма, "валюта"\nПроверка', "amount": "150000.00"},
                id="unicode-and-special-characters",
            ),
        ],
    )
    def test_save_events_encodes_details_as_json(
        self, audit_log: AuditLog, audit_csv_path: Path, details: dict[str, str]
    ) -> None:
        message = 'Перевод, "проверка"\nВторая строка'
        event = audit_log.record_event(
            event_type=AuditEventType.RISK_DETECTED,
            event_severity=AuditEventSeverity.WARNING,
            message=message,
            details=details,
            client_id="client-1",
            transaction_id="tx-1",
        )

        audit_log.save_events()

        with audit_csv_path.open(encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            assert set(reader.fieldnames or []) == set(CSV_FIELDS)
            rows = list(reader)
        assert len(rows) == 1
        assert json.loads(rows[0]["details"]) == details
        assert rows[0]["severity"] == "2"
        assert rows[0]["message"] == message
        assert rows[0]["event_id"] == str(event.get_event_id)
        assert event.to_dict()["details"] == details

    @pytest.mark.parametrize("count", [0, 1, 2, 3])
    def test_load_events_restores_all_rows_and_skips_header(
        self,
        audit_log: AuditLog,
        csv_records: list[dict[str, Any]],
        write_audit_csv: Callable[[list[dict[str, Any]]], None],
        count: int,
    ) -> None:
        expected = csv_records[:count]
        write_audit_csv(expected)

        audit_log.load_events()

        restored = audit_log.get_events()
        assert len(restored) == count
        for event, record in zip(restored, expected):
            assert isinstance(event, AuditEvent)
            assert event.get_event_id == UUID(record["event_id"])
            assert isinstance(event.get_timestamp, datetime)
            assert event.get_timestamp.isoformat() == record["timestamp"]
            assert event.get_event_type is AuditEventType(record["event_type"])
            assert event.get_severity is AuditEventSeverity(record["severity"])
            assert event.to_dict() == record

    def test_loading_same_file_twice_does_not_duplicate_events(
        self,
        audit_log: AuditLog,
        csv_records: list[dict[str, Any]],
        write_audit_csv: Callable[[list[dict[str, Any]]], None],
    ) -> None:
        write_audit_csv(csv_records)

        audit_log.load_events()
        audit_log.load_events()

        assert [event.to_dict() for event in audit_log.get_events()] == csv_records

    def test_save_and_load_preserve_events_in_a_new_log(
        self,
        audit_log: AuditLog,
        audit_csv_path: Path,
        csv_records: list[dict[str, Any]],
    ) -> None:
        original_events = [
            audit_log.record_event(
                event_type=AuditEventType(record["event_type"]),
                event_severity=AuditEventSeverity(record["severity"]),
                message=record["message"],
                details=record["details"],
                client_id=record["client_id"],
                transaction_id=record["transaction_id"],
            )
            for record in csv_records
        ]
        expected = [event.to_dict() for event in original_events]
        audit_log.save_events()
        saved_contents = audit_csv_path.read_bytes()
        restored_log = AuditLog(file_path=str(audit_csv_path))

        restored_log.load_events()

        restored_events = restored_log.get_events()
        assert [event.to_dict() for event in restored_events] == expected
        assert all(
            restored is not original
            for restored, original in zip(restored_events, original_events)
        )
        assert audit_csv_path.read_bytes() == saved_contents

    @pytest.mark.parametrize(
        "filters",
        [
            pytest.param({}, id="no-filters"),
            pytest.param({"client_id": "client-1"}, id="client"),
            pytest.param({"min_severity": AuditEventSeverity.ERROR}, id="severity"),
            pytest.param(
                {"from_time": BASE_TIME, "to_time": BASE_TIME + timedelta(hours=1)},
                id="time-range",
            ),
        ],
    )
    def test_find_in_empty_log_returns_empty_list(
        self, audit_log: AuditLog, filters: dict[str, Any]
    ) -> None:
        assert audit_log.find(**filters) == []

    @pytest.mark.parametrize(
        "filters",
        [
            pytest.param({}, id="omitted"),
            pytest.param(
                {
                    "client_id": None,
                    "transaction_id": None,
                    "min_severity": None,
                    "from_time": None,
                    "to_time": None,
                },
                id="explicit-none",
            ),
        ],
    )
    def test_find_without_filters_returns_all_events_in_order(
        self,
        audit_log: AuditLog,
        events: list[AuditEvent],
        filters: dict[str, Any],
    ) -> None:
        assert audit_log.find(**filters) == events

    @pytest.mark.parametrize(
        ("filters", "expected_indices"),
        [
            pytest.param({"client_id": "client-1"}, [0, 1, 3, 4], id="client"),
            pytest.param({"client_id": "missing"}, [], id="unknown-client"),
            pytest.param({"client_id": ""}, [], id="empty-client-is-a-filter"),
            pytest.param({"transaction_id": "tx-1"}, [0, 1], id="transaction"),
            pytest.param({"transaction_id": "missing"}, [], id="unknown-transaction"),
            pytest.param(
                {"transaction_id": ""}, [], id="empty-transaction-is-a-filter"
            ),
            pytest.param(
                {"min_severity": AuditEventSeverity.INFO},
                [0, 1, 2, 3, 4, 5, 6],
                id="info-and-higher",
            ),
            pytest.param(
                {"min_severity": AuditEventSeverity.WARNING},
                [1, 2, 3, 4],
                id="warning-and-higher",
            ),
            pytest.param(
                {"min_severity": AuditEventSeverity.ERROR}, [2, 3], id="error"
            ),
        ],
    )
    def test_find_applies_each_filter_independently(
        self,
        audit_log: AuditLog,
        events: list[AuditEvent],
        filters: dict[str, Any],
        expected_indices: list[int],
    ) -> None:
        assert audit_log.find(**filters) == [events[i] for i in expected_indices]

    @pytest.mark.parametrize(
        ("filters", "expected_indices"),
        [
            pytest.param(
                {"client_id": "client-1", "min_severity": AuditEventSeverity.WARNING},
                [1, 3, 4],
                id="client-and-warning",
            ),
            pytest.param(
                {"client_id": "client-1", "min_severity": AuditEventSeverity.ERROR},
                [3],
                id="client-and-error",
            ),
            pytest.param(
                {"client_id": "client-1", "transaction_id": "tx-1"},
                [0, 1],
                id="matching-client-and-transaction",
            ),
            pytest.param(
                {"client_id": "client-1", "transaction_id": "tx-2"},
                [],
                id="different-client-and-transaction",
            ),
            pytest.param(
                {"transaction_id": "tx-1", "min_severity": AuditEventSeverity.ERROR},
                [],
                id="transaction-without-errors",
            ),
            pytest.param(
                {
                    "client_id": "client-1",
                    "transaction_id": "tx-3",
                    "min_severity": AuditEventSeverity.ERROR,
                    "from_time": BASE_TIME + timedelta(hours=2),
                    "to_time": BASE_TIME + timedelta(hours=4),
                },
                [3],
                id="all-five-filters",
            ),
            pytest.param(
                {
                    "client_id": "client-1",
                    "min_severity": AuditEventSeverity.ERROR,
                    "from_time": BASE_TIME + timedelta(hours=4),
                },
                [],
                id="no-event-matches-every-condition",
            ),
        ],
    )
    def test_find_combines_filters_with_and(
        self,
        audit_log: AuditLog,
        events: list[AuditEvent],
        filters: dict[str, Any],
        expected_indices: list[int],
    ) -> None:
        assert audit_log.find(**filters) == [events[i] for i in expected_indices]

    @pytest.mark.parametrize(
        ("filters", "expected_indices"),
        [
            pytest.param(
                {"from_time": BASE_TIME + timedelta(hours=4)},
                [4, 5, 6],
                id="lower-bound-inclusive",
            ),
            pytest.param(
                {"to_time": BASE_TIME + timedelta(hours=2)},
                [0, 1],
                id="upper-bound-exclusive",
            ),
            pytest.param(
                {
                    "from_time": BASE_TIME + timedelta(hours=1),
                    "to_time": BASE_TIME + timedelta(hours=3),
                },
                [1, 2],
                id="both-bounds",
            ),
            pytest.param(
                {"from_time": BASE_TIME, "to_time": BASE_TIME},
                [],
                id="equal-bounds",
            ),
            pytest.param(
                {"from_time": BASE_TIME + timedelta(hours=1), "to_time": BASE_TIME},
                [],
                id="reversed-bounds",
            ),
            pytest.param({"to_time": BASE_TIME}, [], id="before-first-event"),
            pytest.param(
                {"from_time": BASE_TIME + timedelta(hours=6, microseconds=1)},
                [],
                id="after-last-event",
            ),
            pytest.param(
                {"to_time": BASE_TIME + timedelta(microseconds=1)},
                [0],
                id="microsecond-after-first-event",
            ),
        ],
    )
    def test_find_uses_inclusive_start_and_exclusive_end(
        self,
        audit_log: AuditLog,
        events: list[AuditEvent],
        filters: dict[str, Any],
        expected_indices: list[int],
    ) -> None:
        assert audit_log.find(**filters) == [events[i] for i in expected_indices]

    def test_find_does_not_modify_log_or_share_result_list(
        self, audit_log: AuditLog, events: list[AuditEvent]
    ) -> None:
        expected = [events[i] for i in [0, 1, 3, 4]]

        first = audit_log.find(client_id="client-1")
        second = audit_log.find(client_id="client-1")

        assert first == second == expected
        assert first is not second
        first.clear()
        assert second == expected
        assert audit_log.get_events() == events
        assert audit_log.find(client_id="client-1") == expected

    def test_find_sees_new_events_without_changing_previous_result(
        self,
        audit_log: AuditLog,
        events: list[AuditEvent],
        record_event_at: Callable[..., AuditEvent],
    ) -> None:
        previous = audit_log.find(client_id="client-1")
        expected_previous = [events[i] for i in [0, 1, 3, 4]]

        new_event = record_event_at(
            BASE_TIME + timedelta(hours=7),
            client_id="client-1",
            transaction_id="tx-new",
        )

        assert previous == expected_previous
        assert audit_log.find(client_id="client-1") == expected_previous + [new_event]

    def test_adjacent_time_ranges_do_not_duplicate_boundary_event(
        self, audit_log: AuditLog, events: list[AuditEvent]
    ) -> None:
        boundary = BASE_TIME + timedelta(hours=2)

        before = audit_log.find(from_time=BASE_TIME, to_time=boundary)
        after = audit_log.find(
            from_time=boundary, to_time=BASE_TIME + timedelta(hours=4)
        )

        assert before == events[:2]
        assert after == events[2:4]
        assert before + after == events[:4]
