from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum, IntEnum
from typing import Any, Optional, Union


class AuditEventType(Enum):
    TRANSACTION_STARTED = "transaction_started"
    RISK_DETECTED = "risk_detected"
    TRANSACTION_SUCCEEDED = "transaction_succeeded"
    TRANSACTION_FAILED = "transaction_failed"
    TRANSACTION_BLOCKED = "transaction_blocked"
    TRANSACTION_RETRY_SCHEDULED = "transaction_retry_scheduled"
    TRANSACTION_RETRY_STARTED = "transaction_retry_started"


class AuditEventSeverity(IntEnum):
    INFO = 1
    WARNING = 2
    ERROR = 3


class AuditEvent:
    _event_id: uuid.UUID
    _event_type: AuditEventType
    _timestamp: datetime
    _severity: AuditEventSeverity
    _message: str
    _details: dict
    _client_id: Optional[str]
    _transaction_id: Optional[str]

    def __init__(
        self,
        event_type: AuditEventType,
        timestamp: datetime,
        message: str,
        details: dict,
        severity: AuditEventSeverity,
        client_id: Optional[Union[str, uuid.UUID]],
        transaction_id: Optional[Union[str, uuid.UUID]],
        event_id=None,
    ):
        if event_id is None:
            event_id = uuid.uuid4()
        self._event_id = event_id
        self._event_type = event_type
        self._timestamp = timestamp
        self._severity = severity
        self._message = message
        self._details = details.copy()
        self._client_id = str(client_id) if client_id is not None else None
        self._transaction_id = (
            str(transaction_id) if transaction_id is not None else None
        )

    @property
    def get_client_id(self) -> Optional[str]:
        return self._client_id

    @property
    def get_transaction_id(self) -> Optional[str]:
        return self._transaction_id

    @property
    def get_event_id(self) -> uuid.UUID:
        return self._event_id

    @property
    def get_event_type(self) -> AuditEventType:
        return self._event_type

    @property
    def get_timestamp(self) -> datetime:
        return self._timestamp

    @property
    def get_severity(self) -> AuditEventSeverity:
        return self._severity

    def to_dict(self) -> dict[str, Any]:
        result = dict()
        result["event_id"] = self._event_id.__str__()
        result["event_type"] = self._event_type.value
        result["timestamp"] = self._timestamp.isoformat()
        result["severity"] = self._severity.value
        result["message"] = self._message
        result["details"] = self._details.copy()
        result["client_id"] = self._client_id
        result["transaction_id"] = self._transaction_id
        return result

    @classmethod
    def from_dict(cls, dict_event: dict) -> AuditEvent:
        return cls(
            event_id=uuid.UUID(dict_event["event_id"]),
            event_type=AuditEventType(dict_event["event_type"]),
            timestamp=datetime.fromisoformat(dict_event["timestamp"]),
            message=dict_event["message"],
            details=(dict_event["details"]).copy(),
            severity=AuditEventSeverity(dict_event["severity"]),
            client_id=dict_event["client_id"],
            transaction_id=dict_event["transaction_id"],
        )
