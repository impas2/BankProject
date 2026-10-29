import csv
import json
from datetime import datetime
from typing import Optional

from models.audit.audit_event import AuditEvent, AuditEventSeverity, AuditEventType
from models.common.bank_time import BANK_TIMEZONE, to_bank_time


def _columns() -> list[str]:
    return [
        "event_id",
        "timestamp",
        "event_type",
        "severity",
        "message",
        "details",
        "client_id",
        "transaction_id",
    ]


class AuditLog:
    def __init__(self, file_path: str):
        self._events: list = list()
        self._file_path: str = file_path

    def record_event(
        self,
        event_type: AuditEventType,
        event_severity: AuditEventSeverity,
        message: str,
        details: dict[str, str],
        client_id=None,
        transaction_id=None,
        *,
        timestamp: Optional[datetime] = None,
    ) -> AuditEvent:
        if timestamp is None:
            timestamp = datetime.now(BANK_TIMEZONE)
        elif not isinstance(timestamp, datetime):
            raise TypeError("Timestamp must be a datetime")
        event = AuditEvent(
            timestamp=timestamp,
            event_type=event_type,
            severity=event_severity,
            message=message,
            details=details,
            client_id=client_id,
            transaction_id=transaction_id,
        )
        self._events.append(event)
        return event

    def save_events(self):
        with open(self._file_path, "w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=_columns())
            writer.writeheader()
            for event in self._events:
                row_event = event.to_dict()
                row_event["details"] = json.dumps(row_event["details"])
                writer.writerow(row_event)

    def load_events(self):
        load_events = list()
        with open(self._file_path, "r", encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            for row in reader:
                row["details"] = json.loads(row["details"])
                row["severity"] = AuditEventSeverity(int(row["severity"]))
                row["client_id"] = row["client_id"] or None
                row["transaction_id"] = row["transaction_id"] or None
                load_events.append(AuditEvent.from_dict(row))
            self._events = load_events

    def find(
        self,
        client_id=None,
        transaction_id=None,
        min_severity=None,
        from_time=None,
        to_time=None,
        event_type=None,
    ) -> list[AuditEvent]:

        results = iter(self._events)

        if client_id is not None:
            client_id = str(client_id)
            results = filter(lambda e: e.get_client_id == client_id, results)

        if event_type is not None:
            event_type = AuditEventType(event_type)
            results = filter(lambda e: e.get_event_type == event_type, results)

        if transaction_id is not None:
            transaction_id = str(transaction_id)
            results = filter(lambda e: e.get_transaction_id == transaction_id, results)

        if min_severity is not None:
            results = filter(lambda e: e.get_severity >= min_severity, results)

        if from_time is not None:
            from_time = to_bank_time(from_time)
            results = filter(
                lambda e: to_bank_time(e.get_timestamp) >= from_time, results
            )

        if to_time is not None:
            to_time = to_bank_time(to_time)
            results = filter(lambda e: to_bank_time(e.get_timestamp) < to_time, results)

        return list(results)

    def get_events(self) -> list[AuditEvent]:
        return list.copy(self._events)
