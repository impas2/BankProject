import uuid
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RiskRule:
    score: int
    description: str
    name: str
    blocking_rule: bool
    _id : uuid.UUID = field(default_factory=uuid.uuid4)

    def __post_init__(self):
        if not isinstance(self.score, int) or isinstance(self.score, bool) or self.score < 0:
            raise ValueError("Score must be an integer and positive finite number")
        if not isinstance(self.description, str):
            raise ValueError("Description must be a string")
        if not isinstance(self.name, str):
            raise ValueError("Name must be a string")
        if not isinstance(self.blocking_rule, bool):
            raise ValueError("Blocking rule must be a boolean")

