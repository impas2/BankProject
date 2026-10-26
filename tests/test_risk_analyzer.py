from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pytest

from models.audit.audit_event import AuditEvent, AuditEventSeverity, AuditEventType
from models.audit.audit_log import AuditLog
from models.common.currency import Currency
from models.compliance.risk_analyzer import RiskAnalyzer
from models.compliance.risk_level import RiskLevel
from models.operations.transaction import Transaction, TransactionType


@pytest.fixture
def risk_analyzer() -> RiskAnalyzer:
    return RiskAnalyzer()


@pytest.fixture
def now() -> datetime:
    return datetime(2026, 10, 26, 12, 1)


@pytest.fixture
def audit_log(tmp_path: Path) -> AuditLog:
    return AuditLog(str(tmp_path / "audit.csv"))


@pytest.fixture
def record_event(audit_log: AuditLog, now: datetime) -> Callable[..., AuditEvent]:
    def record(
        *,
        transaction_id: Optional[str],
        client_id: Optional[str] = "client-1",
        event_type: AuditEventType = AuditEventType.TRANSACTION_STARTED,
        timestamp: Optional[datetime] = None,
        details: Optional[dict[str, str]] = None,
    ) -> AuditEvent:
        return audit_log.record_event(
            event_type=event_type,
            event_severity=AuditEventSeverity.INFO,
            message="Risk analysis test event",
            details={} if details is None else details,
            client_id=client_id,
            transaction_id=transaction_id,
            timestamp=now if timestamp is None else timestamp,
        )

    return record


@pytest.fixture
def history_with_four_operations(
    audit_log: AuditLog,
    record_event: Callable[..., AuditEvent],
    now: datetime,
) -> AuditLog:
    for index in range(4):
        record_event(
            transaction_id=f"tx-{index}",
            timestamp=now - timedelta(seconds=(index + 1) * 10),
        )
    return audit_log


@pytest.fixture
def transfer() -> Transaction:
    return Transaction(
        transaction_type=TransactionType.TRANSFER,
        amount=Decimal("100"),
        currency=Currency.RUB,
        recipient_account_number="recipient-account",
        acceptor_account_number="sender-account",
    )


@pytest.fixture
def successful_transfer_details() -> dict[str, str]:
    return {
        "transaction_type": TransactionType.TRANSFER.value,
        "sender_account_number": "another-account-of-the-same-client",
        "recipient_account_number": "recipient-account",
        "recipient_client_id": "recipient-client",
    }


class TestRiskAnalyzer:
    @pytest.mark.parametrize(
        ("transaction_count", "expected"),
        [
            pytest.param(0, False, id="empty-history"),
            pytest.param(4, False, id="below-threshold"),
            pytest.param(5, True, id="at-threshold"),
            pytest.param(6, True, id="above-threshold"),
        ],
    )
    def test_frequent_operation_requires_five_distinct_transactions(
        self,
        risk_analyzer: RiskAnalyzer,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
        transaction_count: int,
        expected: bool,
    ) -> None:
        for index in range(transaction_count):
            record_event(
                transaction_id=f"tx-{index}",
                timestamp=now - timedelta(seconds=10 + index * 5),
            )

        assert risk_analyzer.frequent_operation(now, "client-1", audit_log) is expected

    @pytest.mark.parametrize(
        ("age", "expected"),
        [
            pytest.param(timedelta(0), True, id="upper-bound-inclusive"),
            pytest.param(timedelta(seconds=60), False, id="lower-bound-exclusive"),
            pytest.param(
                timedelta(seconds=60) - timedelta(microseconds=1),
                True,
                id="just-inside-lower-bound",
            ),
            pytest.param(timedelta(microseconds=1), True, id="just-before-upper-bound"),
            pytest.param(timedelta(microseconds=-1), False, id="future-event"),
            pytest.param(
                timedelta(seconds=60, microseconds=1), False, id="too-old-event"
            ),
        ],
    )
    def test_frequent_operation_uses_open_start_and_closed_end(
        self,
        risk_analyzer: RiskAnalyzer,
        history_with_four_operations: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
        age: timedelta,
        expected: bool,
    ) -> None:
        record_event(transaction_id="fifth-tx", timestamp=now - age)

        assert (
            risk_analyzer.frequent_operation(
                now, "client-1", history_with_four_operations
            )
            is expected
        )

    def test_frequent_operation_counts_each_transaction_once(
        self,
        risk_analyzer: RiskAnalyzer,
        history_with_four_operations: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
    ) -> None:
        record_event(transaction_id="tx-0")

        assert (
            risk_analyzer.frequent_operation(
                now, "client-1", history_with_four_operations
            )
            is False
        )

    @pytest.mark.parametrize(
        "event_type",
        [
            pytest.param(AuditEventType.TRANSACTION_RETRY_STARTED, id="retry-start"),
            pytest.param(AuditEventType.TRANSACTION_SUCCEEDED, id="success"),
        ],
    )
    def test_frequent_operation_ignores_non_start_events(
        self,
        risk_analyzer: RiskAnalyzer,
        history_with_four_operations: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
        event_type: AuditEventType,
    ) -> None:
        record_event(transaction_id="another-tx", event_type=event_type)

        assert (
            risk_analyzer.frequent_operation(
                now, "client-1", history_with_four_operations
            )
            is False
        )

    def test_frequent_operation_ignores_other_clients(
        self,
        risk_analyzer: RiskAnalyzer,
        history_with_four_operations: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
    ) -> None:
        record_event(transaction_id="other-client-tx", client_id="client-2")

        assert (
            risk_analyzer.frequent_operation(
                now, "client-1", history_with_four_operations
            )
            is False
        )

    @pytest.mark.parametrize(
        "transaction_id",
        [
            pytest.param(None, id="missing-transaction-id"),
            pytest.param("", id="empty-transaction-id"),
        ],
    )
    def test_frequent_operation_ignores_missing_transaction_ids(
        self,
        risk_analyzer: RiskAnalyzer,
        history_with_four_operations: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
        transaction_id: Optional[str],
    ) -> None:
        record_event(transaction_id=transaction_id)

        assert (
            risk_analyzer.frequent_operation(
                now, "client-1", history_with_four_operations
            )
            is False
        )

    @pytest.mark.parametrize(
        "client_id",
        [
            pytest.param(None, id="missing-client-id"),
            pytest.param("", id="empty-client-id"),
        ],
    )
    def test_frequent_operation_skips_unknown_client(
        self,
        risk_analyzer: RiskAnalyzer,
        history_with_four_operations: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
        client_id: Optional[str],
    ) -> None:
        record_event(transaction_id="fifth-tx")

        assert (
            risk_analyzer.frequent_operation(
                now, client_id, history_with_four_operations
            )
            is False
        )

    @pytest.mark.parametrize(
        ("amount", "expected_score", "expected_level", "expected_reasons"),
        [
            pytest.param(
                Decimal("100"),
                2,
                RiskLevel.MEDIUM,
                ("Frequent operations",),
                id="frequency-only",
            ),
            pytest.param(
                Decimal("100000"),
                4,
                RiskLevel.HIGH,
                ("Frequent operations", "Large transfer amount"),
                id="frequency-and-large-amount",
            ),
        ],
    )
    def test_analyze_includes_current_transaction_in_frequency_score(
        self,
        risk_analyzer: RiskAnalyzer,
        history_with_four_operations: AuditLog,
        record_event: Callable[..., AuditEvent],
        now: datetime,
        amount: Decimal,
        expected_score: int,
        expected_level: RiskLevel,
        expected_reasons: tuple[str, ...],
        successful_transfer_details: dict[str, str],
    ) -> None:
        transaction = Transaction(
            transaction_type=TransactionType.TRANSFER,
            amount=amount,
            currency=Currency.RUB,
            recipient_account_number="recipient-account",
            acceptor_account_number="sender-account",
        )
        record_event(transaction_id=str(transaction.get_id), timestamp=now)
        record_event(
            transaction_id="previous-successful-transfer",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            timestamp=now - timedelta(days=30),
            details=successful_transfer_details,
        )

        assessment = risk_analyzer.analyze(
            transaction, now, "client-1", history_with_four_operations
        )

        assert assessment.score == expected_score
        assert assessment.level is expected_level
        assert set(assessment.reasons) == set(expected_reasons)
        assert assessment.has_blocking_rules is False

    def test_first_transfer_adds_new_recipient_risk(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
    ) -> None:
        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

        assessment = risk_analyzer.analyze(transfer, now, "client-1", audit_log)

        assert assessment.score == 1
        assert assessment.level is RiskLevel.MEDIUM
        assert assessment.reasons == ("New recipient",)
        assert assessment.has_blocking_rules is False

    @pytest.mark.parametrize(
        "age",
        [
            pytest.param(timedelta(days=30), id="old-transfer"),
            pytest.param(timedelta(microseconds=1), id="just-before-analysis"),
            pytest.param(timedelta(0), id="same-timestamp"),
        ],
    )
    def test_successful_transfer_makes_recipient_familiar(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
        age: timedelta,
    ) -> None:
        record_event(
            transaction_id="previous-transfer",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            timestamp=now - age,
            details=successful_transfer_details,
        )

        assert not risk_analyzer.is_a_new_recipient(
            transfer, now, "client-1", audit_log
        )
        assessment = risk_analyzer.analyze(transfer, now, "client-1", audit_log)
        assert assessment.score == 0
        assert assessment.level is RiskLevel.LOW
        assert assessment.reasons == ()

    @pytest.mark.parametrize(
        "event_type",
        [
            pytest.param(event_type, id=event_type.value)
            for event_type in AuditEventType
            if event_type != AuditEventType.TRANSACTION_SUCCEEDED
        ],
    )
    def test_only_success_events_make_recipient_familiar(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
        event_type: AuditEventType,
    ) -> None:
        record_event(
            transaction_id="previous-attempt",
            event_type=event_type,
            details=successful_transfer_details,
        )

        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

    @pytest.mark.parametrize(
        "transaction_type", [TransactionType.DEPOSIT, TransactionType.WITHDRAW]
    )
    def test_successful_non_transfer_does_not_make_recipient_familiar(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
        transaction_type: TransactionType,
    ) -> None:
        record_event(
            transaction_id="previous-operation",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            details={
                **successful_transfer_details,
                "transaction_type": transaction_type.value,
            },
        )

        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

    def test_another_clients_transfer_does_not_make_recipient_familiar(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
    ) -> None:
        record_event(
            transaction_id="other-clients-transfer",
            client_id="client-2",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            details=successful_transfer_details,
        )

        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

    def test_recipient_is_matched_by_account_number_not_client_id(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
    ) -> None:
        record_event(
            transaction_id="transfer-to-another-account",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            details={
                **successful_transfer_details,
                "recipient_account_number": "another-recipient-account",
                "recipient_client_id": "client-1",
            },
        )

        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

    def test_future_success_does_not_make_recipient_familiar(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
    ) -> None:
        record_event(
            transaction_id="future-transfer",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            timestamp=now + timedelta(microseconds=1),
            details=successful_transfer_details,
        )

        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

    def test_current_transaction_is_excluded_from_success_history(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
    ) -> None:
        record_event(
            transaction_id=str(transfer.get_id),
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            timestamp=now - timedelta(seconds=1),
            details=successful_transfer_details,
        )

        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

    @pytest.mark.parametrize(
        "details",
        [
            pytest.param({}, id="empty-details"),
            pytest.param({"transaction_type": "transfer"}, id="missing-account"),
            pytest.param(
                {"recipient_account_number": "recipient-account"}, id="missing-type"
            ),
            pytest.param(
                {"transaction_type": "transfer", "recipient_client_id": "client-1"},
                id="client-id-is-not-account-number",
            ),
        ],
    )
    def test_incomplete_history_details_do_not_make_recipient_familiar(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        details: dict[str, str],
    ) -> None:
        record_event(
            transaction_id="incomplete-event",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            details=details,
        )

        assert risk_analyzer.is_a_new_recipient(transfer, now, "client-1", audit_log)

    @pytest.mark.parametrize("client_id", [None, ""], ids=["none", "empty"])
    def test_new_recipient_check_skips_unknown_client_without_searching_history(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        monkeypatch: pytest.MonkeyPatch,
        client_id: Optional[str],
    ) -> None:
        def unexpected_search(**filters: object) -> list[AuditEvent]:
            pytest.fail("An unknown client must not trigger a history search")

        monkeypatch.setattr(audit_log, "find", unexpected_search)

        assert not risk_analyzer.is_a_new_recipient(transfer, now, client_id, audit_log)
        assessment = risk_analyzer.analyze(transfer, now, client_id, audit_log)
        assert assessment.score == 0
        assert assessment.level is RiskLevel.LOW

    @pytest.mark.parametrize(
        "transaction_type", [TransactionType.DEPOSIT, TransactionType.WITHDRAW]
    )
    def test_new_recipient_rule_only_applies_to_transfers(
        self,
        risk_analyzer: RiskAnalyzer,
        now: datetime,
        audit_log: AuditLog,
        transaction_type: TransactionType,
    ) -> None:
        transaction = Transaction(
            transaction_type, Decimal("100"), Currency.RUB, "recipient", "sender"
        )

        assert not risk_analyzer.is_a_new_recipient(
            transaction, now, "client-1", audit_log
        )
        assessment = risk_analyzer.analyze(transaction, now, "client-1", audit_log)
        assert assessment.score == 0

    def test_matching_transfer_can_be_between_unrelated_events(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
    ) -> None:
        for index, recipient_number in enumerate(
            ("unrelated-first", "recipient-account", "unrelated-last")
        ):
            record_event(
                transaction_id=f"previous-transfer-{index}",
                event_type=AuditEventType.TRANSACTION_SUCCEEDED,
                details={
                    **successful_transfer_details,
                    "recipient_account_number": recipient_number,
                },
            )

        assert not risk_analyzer.is_a_new_recipient(
            transfer, now, "client-1", audit_log
        )

    def test_successful_recipient_history_survives_csv_reload(
        self,
        risk_analyzer: RiskAnalyzer,
        transfer: Transaction,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        successful_transfer_details: dict[str, str],
    ) -> None:
        record_event(
            transaction_id="previous-transfer",
            event_type=AuditEventType.TRANSACTION_SUCCEEDED,
            details=successful_transfer_details,
        )
        audit_log.save_events()
        audit_log.load_events()

        assert not risk_analyzer.is_a_new_recipient(
            transfer, now, "client-1", audit_log
        )

    @pytest.mark.parametrize(
        ("amount", "previous_count", "expected_score", "expected_reasons"),
        [
            pytest.param(
                "100000",
                0,
                3,
                {"New recipient", "Large transfer amount"},
                id="large-amount-and-new-recipient",
            ),
            pytest.param(
                "100",
                4,
                3,
                {"New recipient", "Frequent operations"},
                id="frequency-and-new-recipient",
            ),
            pytest.param(
                "100000",
                4,
                5,
                {"New recipient", "Large transfer amount", "Frequent operations"},
                id="all-three-rules",
            ),
        ],
    )
    def test_new_recipient_score_combines_with_other_rules(
        self,
        risk_analyzer: RiskAnalyzer,
        now: datetime,
        audit_log: AuditLog,
        record_event: Callable[..., AuditEvent],
        amount: str,
        previous_count: int,
        expected_score: int,
        expected_reasons: set[str],
    ) -> None:
        for index in range(previous_count):
            record_event(transaction_id=f"previous-start-{index}")
        transaction = Transaction(
            TransactionType.TRANSFER, Decimal(amount), Currency.RUB, "new", "sender"
        )
        record_event(transaction_id=str(transaction.get_id))

        assessment = risk_analyzer.analyze(transaction, now, "client-1", audit_log)

        assert assessment.score == expected_score
        assert assessment.level is RiskLevel.HIGH
        assert set(assessment.reasons) == expected_reasons
        assert assessment.has_blocking_rules is False
