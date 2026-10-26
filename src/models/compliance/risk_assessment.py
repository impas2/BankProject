from dataclasses import dataclass

from models.compliance.risk_level import RiskLevel


@dataclass(frozen=True)
class RiskAssessment:
    score: int
    reasons: tuple[str, ...]
    has_blocking_rules: bool

    def __post_init__(self):
        if not isinstance(self.score, int) or isinstance(self.score, bool) or self.score < 0:
            raise ValueError("Score must be an integer and positive finite number")
        if not isinstance(self.reasons, tuple):
            raise ValueError("Reasons must be a tuple")
        if not isinstance(self.has_blocking_rules, bool):
            raise ValueError("Has blocking rules must be a boolean")
        for reason in self.reasons:
            if not isinstance(reason, str):
                raise ValueError("Reason must be a string")

    @property
    def level(self):
        if self.has_blocking_rules:
            return RiskLevel.HIGH

        if self.score >= 3:
            return RiskLevel.HIGH
        elif self.score >= 1:
            return RiskLevel.MEDIUM
        else:
            return RiskLevel.LOW
