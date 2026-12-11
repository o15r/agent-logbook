"""Common model produced by adapters."""
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Message:
    external_id: str
    role: str                     # user | assistant
    ts: datetime | None
    text: str
    model: str = ""
    tool_names: list[str] = field(default_factory=list)
    sidechain: bool = False


@dataclass
class Usage:
    """Token usage of one model response, identified so that repeated lines count once."""
    response_id: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    ts: datetime | None = None


@dataclass
class RateLimit:
    window_name: str
    utilization: float | None
    resets_at: datetime | None
    status: str
    observed_at: datetime


@dataclass
class Parsed:
    messages: list[Message] = field(default_factory=list)
    usage: list[Usage] = field(default_factory=list)
    rate_limits: list[RateLimit] = field(default_factory=list)
    # session fields seen in this batch (only set keys are updated)
    session: dict = field(default_factory=dict)
    first_ts: datetime | None = None
    last_ts: datetime | None = None
