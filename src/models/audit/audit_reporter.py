from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Union
from uuid import UUID

from models.audit.audit_event import AuditEvent, AuditEventType
from models.audit.audit_log import AuditLog
from models.common.bank_time import to_bank_time
from models.compliance.risk_level import RiskLevel

_STATUS_BY_EVENT = {
    AuditEventType.TRANSACTION_STARTED: "PROCESSING",
    AuditEventType.TRANSACTION_RETRY_STARTED: "PROCESSING",
    AuditEventType.TRANSACTION_RETRY_SCHEDULED: "PENDING",
    AuditEventType.TRANSACTION_SUCCEEDED: "SUCCESS",
    AuditEventType.TRANSACTION_FAILED: "FAILED",
    AuditEventType.TRANSACTION_BLOCKED: "BLOCKED",
}


@dataclass
class SuspiciousOperationReportRow:
    transaction_id: str
    client_id: Optional[str]
    transaction_type: str
    amount: str
    currency: str
    recipient_account_number: str
    acceptor_account_number: str
    timestamp: str
    risk_level_max: RiskLevel
    causes: list[str]
    operation_result: str


@dataclass
class ClientRiskProfile:
    client_id: str
    total_operations: int
    suspicious_operations: int
    suspicious_ratio: float
    status_counts: dict[str, int]
    risk_level_max: RiskLevel
    last_risk_at: Optional[datetime]
    causes: list[str]


@dataclass
class ErrorStatics:
    total_errors: int
    affected_operations: int
    last_error_at: Optional[datetime]
    errors_by_type: dict[str, int]
    errors_by_transaction_type: dict[str, int]


class AuditReporter:
    audit_log: AuditLog

    def __init__(self, audit_log: AuditLog):
        self.audit_log = audit_log

    def get_suspicious_operations(
        self, from_time: datetime, to_time: datetime
    ) -> list[SuspiciousOperationReportRow]:
        """Return risks in [from_time, to_time) with status as of to_time."""
        from_time = to_bank_time(from_time)
        # Earlier events may describe the state of a retry within the period.
        operations_log = sorted(
            self.audit_log.find(to_time=to_time),
            key=lambda event: to_bank_time(event.get_timestamp),
        )
        result_report: list[SuspiciousOperationReportRow] = []
        grouped_operations: dict[str, list[AuditEvent]] = defaultdict(list)

        for operation in operations_log:
            transaction_id = operation.get_transaction_id
            if not transaction_id:
                continue
            grouped_operations[transaction_id].append(operation)

        for transaction_id, operations in grouped_operations.items():
            risk_events = [
                event
                for event in operations
                if to_bank_time(event.get_timestamp) >= from_time
                and event.get_event_type
                in (AuditEventType.RISK_DETECTED, AuditEventType.TRANSACTION_BLOCKED)
            ]
            if not risk_events:
                continue

            event_data = risk_events[0].to_dict()
            risk_details = [event.to_dict()["details"] for event in risk_events]
            details = risk_details[0]
            risk_level_max = max(RiskLevel[item["risk_level"]] for item in risk_details)
            causes = list(
                dict.fromkeys(
                    item["risk_reasons"]
                    for item in risk_details
                    if item["risk_reasons"]
                )
            )
            operation_result = "UNKNOWN"
            for operation in operations:
                status = _STATUS_BY_EVENT.get(operation.get_event_type)
                if status is not None:
                    operation_result = status

            result_report.append(
                SuspiciousOperationReportRow(
                    transaction_id=transaction_id,
                    client_id=event_data["client_id"],
                    transaction_type=details["transaction_type"],
                    amount=details["amount"],
                    currency=details["currency"],
                    recipient_account_number=details["recipient_account_number"],
                    acceptor_account_number=details["sender_account_number"],
                    timestamp=event_data["timestamp"],
                    risk_level_max=risk_level_max,
                    causes=causes,
                    operation_result=operation_result,
                )
            )

        return result_report

    def get_client_risk_profile(
        self, client_id: Union[str, UUID], from_time: datetime, to_time: datetime
    ) -> ClientRiskProfile:
        """Summarize unique operations in [from_time, to_time); ratio is 0..1."""
        if not isinstance(client_id, (str, UUID)):
            raise TypeError("Client ID must be a string or UUID")
        if isinstance(client_id, str) and not client_id.strip():
            raise ValueError("Client ID must not be empty")
        client_id = str(client_id)
        from_time = to_bank_time(from_time)

        events = sorted(
            self.audit_log.find(client_id=client_id, to_time=to_time),
            key=lambda event: to_bank_time(event.get_timestamp),
        )
        transaction_ids: set[str] = set()
        suspicious_ids: set[str] = set()
        statuses: dict[str, str] = {}
        risk_level_max = RiskLevel.LOW
        last_risk_at = None
        causes: list[str] = []

        for event in events:
            transaction_id = event.get_transaction_id
            if not transaction_id:
                continue
            statuses[transaction_id] = _STATUS_BY_EVENT.get(
                event.get_event_type, statuses.get(transaction_id, "UNKNOWN")
            )
            if to_bank_time(event.get_timestamp) < from_time:
                continue
            transaction_ids.add(transaction_id)

            if event.get_event_type in (
                AuditEventType.RISK_DETECTED,
                AuditEventType.TRANSACTION_BLOCKED,
            ):
                suspicious_ids.add(transaction_id)
                details = event.to_dict()["details"]
                risk_level_max = max(risk_level_max, RiskLevel[details["risk_level"]])
                last_risk_at = event.get_timestamp
                reason = details["risk_reasons"]
                if reason and reason not in causes:
                    causes.append(reason)

        total = len(transaction_ids)
        return ClientRiskProfile(
            client_id=client_id,
            total_operations=total,
            suspicious_operations=len(suspicious_ids),
            suspicious_ratio=len(suspicious_ids) / total if total else 0.0,
            status_counts=dict(Counter(statuses[tx_id] for tx_id in transaction_ids)),
            risk_level_max=risk_level_max,
            last_risk_at=last_risk_at,
            causes=causes,
        )

    def get_error_statistics(
        self, from_time: datetime, to_time: datetime
    ) -> ErrorStatics:
        error_operations = self.audit_log.find(
            event_type=AuditEventType.TRANSACTION_FAILED,
            from_time=from_time,
            to_time=to_time,
        )

        total_errors = error_operations.__len__()
        affected_operations = set()
        last_error_at = None
        error_type_counter = Counter[str]()
        error_by_transaction_type = Counter[str]()

        for operation in error_operations:
            transaction_id = operation.get_transaction_id
            if transaction_id:
                affected_operations.add(transaction_id)
            details = operation.to_dict()["details"]

            error_type = details.get("error_type") or "UNKNOWN"
            error_by_transaction = details.get("transaction_type") or "UNKNOWN"

            error_type_counter[error_type] += 1
            error_by_transaction_type[error_by_transaction] += 1
            if last_error_at is None or to_bank_time(
                operation.get_timestamp
            ) >= to_bank_time(last_error_at):
                last_error_at = operation.get_timestamp

        return ErrorStatics(
            total_errors=total_errors,
            affected_operations=affected_operations.__len__(),
            errors_by_type=dict(error_type_counter),
            errors_by_transaction_type=dict(error_by_transaction_type),
            last_error_at=last_error_at,
        )
