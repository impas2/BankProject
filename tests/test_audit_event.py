import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from models.audit.audit_event import AuditEvent, AuditEventSeverity, AuditEventType

EVENT_TIME = datetime(
    2026, 10, 16, 10, 30, 15, 123456, tzinfo=timezone(timedelta(hours=5))
)


@pytest.fixture
def event_data() -> dict[str, Any]:
    """Формат to_dict: details — словарь, severity — число, UUID и время — строки."""
    return {
        "event_id": "12345678-1234-5678-1234-567812345678",
        "event_type": "risk_detected",
        "timestamp": "2026-10-16T10:30:15.123456+05:00",
        "severity": 2,
        "message": 'Подозрительная операция: "крупная сумма"\nНужна проверка',
        "details": {"reason": "Крупная сумма", "amount": "150000.00"},
        "client_id": "client-1",
        "transaction_id": "tx-1",
    }


@pytest.fixture
def audit_event(event_data: dict[str, Any]) -> AuditEvent:
    return AuditEvent(
        event_type=AuditEventType.RISK_DETECTED,
        timestamp=EVENT_TIME,
        severity=AuditEventSeverity.WARNING,
        message=event_data["message"],
        details=dict(event_data["details"]),
        client_id="client-1",
        transaction_id="tx-1",
    )


class TestAuditEvent:
    def test_uuid_references_are_normalized_to_json_serializable_strings(
        self, event_data: dict[str, Any]
    ) -> None:
        client_id, transaction_id = uuid4(), uuid4()
        event_data["client_id"] = client_id
        event_data["transaction_id"] = transaction_id

        event = AuditEvent.from_dict(event_data)

        assert event.get_client_id == str(client_id)
        assert event.get_transaction_id == str(transaction_id)
        restored = AuditEvent.from_dict(json.loads(json.dumps(event.to_dict())))
        assert restored.to_dict() == event.to_dict()

    @pytest.mark.parametrize(
        "id_argument",
        [
            pytest.param({}, id="omitted-id"),
            pytest.param({"event_id": None}, id="explicit-none"),
        ],
    )
    def test_constructor_generates_unique_ids(
        self, id_argument: dict[str, Any]
    ) -> None:
        events = [
            AuditEvent(
                event_type=AuditEventType.TRANSACTION_STARTED,
                timestamp=EVENT_TIME,
                severity=AuditEventSeverity.INFO,
                message="Новое событие",
                details={},
                client_id="client-1",
                transaction_id="tx-1",
                **id_argument,
            )
            for _ in range(2)
        ]

        assert all(isinstance(event.get_event_id, UUID) for event in events)
        assert events[0].get_event_id != events[1].get_event_id

    def test_constructor_copies_source_details(
        self, event_data: dict[str, Any]
    ) -> None:
        details = event_data["details"]
        expected = dict(details)
        event = AuditEvent(
            event_type=AuditEventType.RISK_DETECTED,
            timestamp=EVENT_TIME,
            severity=AuditEventSeverity.WARNING,
            message="Крупная сумма",
            details=details,
            client_id="client-1",
            transaction_id="tx-1",
        )

        details.clear()

        assert event.to_dict()["details"] == expected

    def test_to_dict_serializes_all_fields(
        self, audit_event: AuditEvent, event_data: dict[str, Any]
    ) -> None:
        expected = {**event_data, "event_id": str(audit_event.get_event_id)}

        result = audit_event.to_dict()

        assert result == expected
        assert isinstance(result["event_id"], str)
        assert isinstance(result["timestamp"], str)
        assert type(result["severity"]) is int
        assert isinstance(result["details"], dict)
        assert json.loads(json.dumps(result, ensure_ascii=False)) == expected

    def test_to_dict_returns_independent_dictionary(
        self, audit_event: AuditEvent
    ) -> None:
        result = audit_event.to_dict()
        result["client_id"] = "another-client"
        result["message"] = "Изменённое сообщение"
        del result["timestamp"]

        assert audit_event.get_client_id == "client-1"
        assert audit_event.to_dict()["message"] != "Изменённое сообщение"
        assert audit_event.get_timestamp == EVENT_TIME

    def test_to_dict_copies_details(self, audit_event: AuditEvent) -> None:
        expected_details = {"reason": "Крупная сумма", "amount": "150000.00"}

        result = audit_event.to_dict()
        result["details"]["amount"] = "0"
        result["details"]["extra"] = "Добавлено снаружи"

        assert audit_event.to_dict()["details"] == expected_details

    def test_from_dict_restores_field_types_and_values(
        self, event_data: dict[str, Any]
    ) -> None:
        restored = AuditEvent.from_dict(event_data)

        assert isinstance(restored, AuditEvent)
        assert isinstance(restored.get_event_id, UUID)
        assert isinstance(restored.get_timestamp, datetime)
        assert restored.get_timestamp == EVENT_TIME
        assert restored.get_event_type is AuditEventType.RISK_DETECTED
        assert restored.get_severity is AuditEventSeverity.WARNING
        assert restored.get_client_id == "client-1"
        assert restored.get_transaction_id == "tx-1"
        # Для message и details пока нет отдельных публичных свойств.
        assert restored.to_dict()["message"] == event_data["message"]
        assert restored.to_dict()["details"] == event_data["details"]

    def test_from_dict_preserves_original_event_id(
        self, event_data: dict[str, Any]
    ) -> None:
        restored = AuditEvent.from_dict(event_data)

        assert restored.get_event_id == UUID("12345678-1234-5678-1234-567812345678")

    @pytest.mark.parametrize("event_type", list(AuditEventType))
    def test_event_type_survives_conversion(
        self, event_data: dict[str, Any], event_type: AuditEventType
    ) -> None:
        event_data["event_type"] = event_type.value

        restored = AuditEvent.from_dict(event_data)

        assert restored.get_event_type is event_type
        assert restored.to_dict()["event_type"] == event_type.value

    @pytest.mark.parametrize("severity", list(AuditEventSeverity))
    def test_severity_survives_conversion(
        self, event_data: dict[str, Any], severity: AuditEventSeverity
    ) -> None:
        event_data["severity"] = severity.value

        restored = AuditEvent.from_dict(event_data)

        assert restored.get_severity is severity
        assert restored.to_dict()["severity"] == severity.value

    def test_from_dict_does_not_modify_input(self, event_data: dict[str, Any]) -> None:
        before = deepcopy(event_data)

        AuditEvent.from_dict(event_data)

        assert event_data == before

    def test_from_dict_copies_details(self, event_data: dict[str, Any]) -> None:
        restored = AuditEvent.from_dict(event_data)

        event_data["details"]["amount"] = "0"
        event_data["details"].clear()

        assert restored.to_dict()["details"] == {
            "reason": "Крупная сумма",
            "amount": "150000.00",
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
    def test_round_trip_preserves_all_fields(
        self, event_data: dict[str, Any], details: dict[str, str]
    ) -> None:
        original = AuditEvent(
            event_type=AuditEventType.RISK_DETECTED,
            timestamp=EVENT_TIME,
            severity=AuditEventSeverity.WARNING,
            message=event_data["message"],
            details=details,
            client_id="client-1",
            transaction_id="tx-1",
        )
        serialized = original.to_dict()

        restored = AuditEvent.from_dict(serialized)

        assert restored is not original
        assert restored.to_dict() == serialized

    @pytest.mark.parametrize(
        "timestamp",
        [
            pytest.param("2026-10-16T10:30:15", id="naive"),
            pytest.param("2026-10-16T10:30:15.123456+00:00", id="utc"),
            pytest.param("2026-10-16T10:30:15.123456+05:00", id="utc-plus-five"),
        ],
    )
    def test_timestamp_keeps_precision_and_timezone(
        self, event_data: dict[str, Any], timestamp: str
    ) -> None:
        event_data["timestamp"] = timestamp

        restored = AuditEvent.from_dict(event_data)

        assert restored.get_timestamp.isoformat() == timestamp
        assert restored.to_dict()["timestamp"] == timestamp

    @pytest.mark.parametrize(
        ("field", "invalid_value"),
        [
            pytest.param("event_id", "not-a-uuid", id="invalid-uuid"),
            pytest.param("event_type", "unknown_event", id="unknown-event-type"),
            pytest.param("timestamp", "not-a-date", id="invalid-timestamp"),
            pytest.param("severity", 999, id="unknown-severity"),
        ],
    )
    def test_from_dict_rejects_invalid_serialized_values(
        self, event_data: dict[str, Any], field: str, invalid_value: Any
    ) -> None:
        event_data[field] = invalid_value

        with pytest.raises(ValueError):
            AuditEvent.from_dict(event_data)
