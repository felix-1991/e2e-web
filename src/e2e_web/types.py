"""Public configuration, result objects and integration protocols."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any, Callable, Literal, Protocol

VisionMode = bool | Literal['on_demand', 'only']


class Executor(Protocol):
    """Decision seam: observe/action logic remains owned by the harness."""

    def complete(self, request: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        """Return actions, a verdict or an extraction under the remaining timeout."""
        ...


class CacheStore(Protocol):
    """Custom stores return untrusted JSON; the SDK validates every entry."""

    writable: bool

    def read(self, key: str) -> dict[str, Any] | None: ...
    def write(self, key: str, entry: dict[str, Any]) -> None: ...
    def delete(self, key: str) -> None: ...


@dataclass(frozen=True)
class CacheConfig:
    """Replay storage settings; CI defaults to read-only when mode is omitted."""

    mode: Literal["off", "read-only", "read-write"] | None = None
    directory: Path | str = ".e2e/cache"
    strict: bool = False
    store: CacheStore | None = None
    # A retried attempt does not replay what the previous attempt recorded: the
    # recording is what just failed, and replaying it repeats the same outcome.
    attempt: int = 0


@dataclass(frozen=True)
class AgentConfig:
    """Session ceilings and vision default; per-call overrides may only lower budgets."""

    timeout: float = 30
    judgment_timeout: float = 30
    max_actions: int = 50
    max_model_calls: int = 60
    context: str = ""
    name: str = "default"
    on_before_action: Callable[[dict[str, Any]], None] | None = None
    on_action: Callable[[dict[str, Any]], None] | None = None
    vision: VisionMode | None = None
    # One browser operation gets its own budget, so a control that never becomes
    # actionable is reported to the model instead of ending the step.
    action_timeout: float = 20
    # Bounds model input using a UTF-8 and image-size estimate. The built-in
    # browser adapter applies it after compacting the observation.
    max_input_tokens: int | None = None
    # A built-in Chat Completions executor keeps one conversation per step and
    # sends screen differences after the first look. Disable for a provider or
    # gateway that dislikes multi-message requests.
    stateful: bool = True


@dataclass(frozen=True)
class ObservationConfig:
    """Global limits across the main document and its frames."""

    max_nodes: int = 200
    max_elements: int = 10000
    max_bytes: int = 65536
    max_frames: int = 20
    max_depth: int = 8


@dataclass(frozen=True)
class Secret:
    """A named secret; only the SDK resolves its value for a field fill."""

    name: str
    value: str = field(repr=False)
    purpose: str = "credential"


@dataclass(frozen=True)
class Unique:
    """Per-run input stored as a template slot in a replay recording."""

    value: str

    def __post_init__(self) -> None:
        from .errors import E2EError

        if not isinstance(self.value, str) or not self.value.strip():
            raise E2EError("INVALID_ARGUMENT", "Unique value must be a non-empty, non-whitespace string")
        if "{{e2e_unique:" in self.value:
            raise E2EError("INVALID_ARGUMENT", "Unique value must not contain the template marker prefix")


@dataclass
class ActResult:
    """Result of one act, independent of pytest/unittest reporting."""

    summary: str
    actions: int
    model_calls: int
    cache: dict[str, Any]


@dataclass(frozen=True)
class StepTurn:
    """One bounded model turn in a step's diagnostics."""

    index: int
    calls: tuple[str, ...]
    outcome: str


@dataclass
class StepRecord:
    """Safe inspectable step events; retained in session.steps."""

    index: int
    api: str
    instruction: str
    status: str = "running"
    actions: int = 0
    model_calls: int = 0
    duration: float = 0
    cache: dict[str, Any] = field(default_factory=dict)
    error: dict[str, str] | None = None
    explanation: str = ""
    model_usage: dict[str, Any] = field(default_factory=dict)
    app_log: list[dict[str, str]] = field(default_factory=list)
    reasoning: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    screenshot: str | None = None
    turns: list[StepTurn] = field(default_factory=list)


@dataclass(frozen=True)
class DownloadedFile:
    """One saved download captured by ``session.wait_for_download(s)``."""

    path: str
    absolute_path: Path
    suggested_filename: str


@dataclass(frozen=True)
class VideoSegment:
    """One finalized browser video and the UTC instant its capture began."""

    path: Path | None
    started_at: str
    url: str | None = None
    media_type: str | None = None


@dataclass(frozen=True)
class BrowserLease:
    """Exclusive remote CDP lease yielded by a browser provider."""

    endpoint: str
    headers: Mapping[str, str] = field(default_factory=dict)
    reconnect_endpoint: str | Callable[[float], Any] | None = None
    persistent: bool = False
    id: str | None = None


@dataclass(frozen=True)
class Tool:
    """Trusted project tool; mutations spend the action budget and end a recorded prefix."""

    name: str
    description: str
    schema: dict[str, Any]
    handler: Callable[..., Any]
    mutates: bool = False
    platforms: tuple[str, ...] | None = None


class Engine(Protocol):
    """Useful for custom adapters and deterministic contract tests."""

    name: str

    def observe(self, *, timeout: float) -> dict[str, Any]: ...
    def perform(self, action: dict[str, Any], *, timeout: float) -> Any: ...

    def fill_secret(self, descriptor: dict[str, Any], secret: Secret, *, timeout: float) -> None:
        """Authorize an enabled editable sink; password purpose requires a password input."""
        ...


@dataclass
class Cancellation:
    """Cooperative cancellation token shared with the host framework."""

    event: Event = field(default_factory=Event)

    def cancel(self) -> None:
        """Prevent the next operation; an in-flight synchronous call must return first."""
        self.event.set()
