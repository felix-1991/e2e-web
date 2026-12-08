"""Synchronous, Web-only agent SDK for pytest, unittest and other hosts."""

from ._redact import StreamRedactor
from .browser import BrowserEngine
from .browser_controls import BrowserKeyboard, BrowserMouse, COMPUTED_STYLE_PROPERTIES
from .cache import FileCacheStore, StructuredDelta, StructuredMismatch
from .config import load_env
from .doctor import DoctorCheck, run_web_doctor
from .errors import AssertionFailed, E2EError, ErrorCategory, ReplayStale, StepTimeout
from .expectations import PollExpectation, ValueExpectation, VerifiedExpectation
from .explore import FINDING_TOOL_NAME
from .explore_change import read_explore_change
from .explore_state import (
    ExploreBudgets,
    ExploreChange,
    ExploreFinding,
    ExploreResult,
    ExploreState,
    ExploreStep,
    OpenedStep,
)
from .keys import KEY_MODIFIERS, KEY_NAMES, ParsedKey, parse_key, require_key
from .matchers import (
    AsymmetricMatcher,
    any_of,
    anything,
    array_containing,
    object_containing,
    string_containing,
    string_matching,
)
from .model_errors import (
    MODEL_USER_AGENT,
    is_forced_tool_choice_rejected,
    mark_unserved_model,
    unserved_model_explanation,
)
from .models import ChatCompletionsExecutor, DeepSeekExecutor, FunctionExecutor
from .poll_samples import NEGATION_GRACE, SampleHistory
from .routes import RoutePattern, WebRequest, WebResponse, WebRoute
from .sdk import Web
from .session import Agent, WebSession
from .session_state import SessionState
from .step_executor import (
    ExecutorActions,
    ExecutorAttempt,
    ExecutorBudgets,
    ExecutorModelCall,
    ExecutorStep,
    ExecutorTargetInfo,
    ReplayedPrefix,
    StepExecutor,
    StepExecutorContext,
    StepVerdict,
    is_step_executor,
)
from .tabs import BrowserTab
from .tools import ToolContext, define_tool, is_defined_tool, tool_applies_to
from .types import (
    ActResult,
    AgentConfig,
    BrowserLease,
    CacheConfig,
    CacheStore,
    Cancellation,
    DownloadedFile,
    Engine,
    Executor,
    ObservationConfig,
    Secret,
    StepRecord,
    StepTurn,
    Tool,
    Unique,
    VideoSegment,
    VisionMode,
)
from .video import ProviderVideo
from .visual_baselines import VisualComparison
from .web_locator import WebLocator
from .web_screen import WebScreen

load_env()

__all__ = [
    "Web", "WebSession", "WebScreen", "WebLocator", "SessionState", "Agent", "BrowserEngine", "BrowserKeyboard", "BrowserMouse",
    "BrowserLease", "BrowserTab", "ProviderVideo", "COMPUTED_STYLE_PROPERTIES",
    "DoctorCheck", "run_web_doctor",
    "KEY_MODIFIERS", "KEY_NAMES", "ParsedKey", "parse_key", "require_key",
    "ToolContext", "define_tool", "is_defined_tool", "tool_applies_to",
    "ExploreBudgets", "ExploreChange", "ExploreFinding", "ExploreResult", "ExploreState", "ExploreStep", "OpenedStep",
    "FINDING_TOOL_NAME", "read_explore_change", "StreamRedactor", "ErrorCategory",
    "MODEL_USER_AGENT", "is_forced_tool_choice_rejected", "mark_unserved_model", "unserved_model_explanation",
    "AgentConfig", "CacheConfig", "CacheStore", "FileCacheStore", "StructuredDelta", "StructuredMismatch",
    "Executor", "StepExecutor", "StepExecutorContext", "StepVerdict", "ExecutorStep", "ExecutorAttempt",
    "ExecutorTargetInfo", "ExecutorModelCall", "ExecutorBudgets", "ExecutorActions", "ReplayedPrefix",
    "is_step_executor", "Engine", "ChatCompletionsExecutor", "DeepSeekExecutor", "ObservationConfig",
    "FunctionExecutor", "SampleHistory", "NEGATION_GRACE", "VisualComparison",
    "VerifiedExpectation", "PollExpectation", "ValueExpectation",
    "AsymmetricMatcher", "any_of", "anything", "object_containing", "array_containing",
    "string_containing", "string_matching",
    "Secret", "Unique", "Cancellation", "Tool", "ActResult", "StepRecord", "StepTurn", "DownloadedFile",
    "WebRequest", "WebResponse", "WebRoute", "RoutePattern", "VisionMode", "VideoSegment",
    "E2EError", "AssertionFailed", "ReplayStale", "StepTimeout", "load_env",
]
