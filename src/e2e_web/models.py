"""Model adapters; custom executors do not need this HTTP implementation."""

from __future__ import annotations

from contextvars import ContextVar
import json
import time
from typing import Any, Callable
from urllib.request import urlopen

from ._utils import canonical, positive, truncate_utf8
from .config import _ChatCompletionsSettings, _DeepSeekSettings
from .errors import E2EError, StepTimeout
from .model_compaction import (
    NON_OVERFLOW_PATTERNS,
    OVERFLOW_PATTERNS,
    _CONTROL_ROLES,
    _EMPTY_TEXT,
    _FALSE_FLAGS,
    _NODE_RULES,
    _SCREENSHOT_ELIDED_PART,
    _STATE_UPDATE_RULES,
    _WIRE_ORDER,
    _compact_record,
    _elide_superseded_screens,
    _elide_superseded_screenshots,
    _fit_input_budget,
    _included,
    _map_action_refs,
    _model_observation,
    _record_usage,
    _screenshot_tokens,
    _transcript_bytes,
    _wire_content,
    is_context_overflow,
)
from .model_errors import (
    is_forced_tool_choice_rejected,
    is_structured_format_rejected,
    model_request_headers,
    strip_json_fences,
)
from .model_prompts import (
    RULES,
    _EXPLORE_RULES,
    _JUDGMENT_OUTPUT,
    _JUDGMENT_RULES,
    _MAX_BATCH_ACTIONS,
    _TOOL_FIELDS,
    _VISUAL_RULES,
    _decision_tools,
    _schema_envelope,
    _tool_decision,
)
from .model_stateful import (
    apply_budget_limit as _apply_budget_limit_helper,
    compact_stateful_transcript as _compact_stateful_transcript,
    finalize_response_state as _finalize_response_state_helper,
    prepare_observation_turn as _prepare_observation_turn_helper,
    prepare_stateful_turn as _prepare_stateful_turn_helper,
)
from .model_transport import error_body as _error_body, post_json_with_retries, retry_after_seconds as _retry_after
from .provider_hints import apply_provider_hints

_AUTO_TOOL_CHOICE: set[tuple[str, str]] = set()
# Scoped to one synchronous decision, including transports wrapped by user executors.
_model_step: ContextVar[tuple | None] = ContextVar("e2e_model_step", default=None)


class FunctionExecutor:
    """Adapt a trusted Python decision function for tests or another model SDK."""

    def __init__(self, function: Callable[..., dict[str, Any]]):
        self.function = function

    def complete(self, request: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        """Delegate with the remaining deadline; the function must honor it."""
        return self.function(request, timeout=timeout)


class ChatCompletionsExecutor:
    """Compatible Chat Completions transport with bounded JSON and error mapping."""

    MAX_TRANSPORT_RETRIES = 5
    STALL_SECONDS = 120

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout: float = 30,
        headers: dict[str, str] | None = None,
        json_mode: bool = False,
        request_options: dict[str, Any] | None = None,
        supports_vision: bool = True,
        max_input_tokens: int | None = None,
        price_per_mtok: tuple[float, float] | tuple[float, float, float] | None = None,
        native_tools: bool = False,
    ):
        settings = _ChatCompletionsSettings.resolve(endpoint=endpoint, model=model, api_key=api_key)
        self.endpoint, self.model, self.api_key = settings.endpoint, settings.model, settings.api_key
        self.timeout = positive(timeout, "model timeout")
        if max_input_tokens is not None and (type(max_input_tokens) is not int or max_input_tokens < 1):
            raise E2EError("INVALID_ARGUMENT", "max_input_tokens must be a positive integer")
        self.max_input_tokens = max_input_tokens
        if price_per_mtok is not None and (
            not isinstance(price_per_mtok, tuple)
            or len(price_per_mtok) not in {2, 3}
            or not all(isinstance(value, (int, float)) and value >= 0 for value in price_per_mtok)
        ):
            raise E2EError(
                "INVALID_ARGUMENT",
                "price_per_mtok must be an (input, output) or (input, output, cached_input) tuple of non-negative numbers",
            )
        self.price_per_mtok = price_per_mtok
        self.headers = dict(headers or {})
        self.json_mode, self.supports_vision = json_mode, supports_vision
        self.native_tools = native_tools
        self.request_options = dict(request_options or {})
        if set(self.request_options) & {"model", "messages", "stream"}:
            raise E2EError("INVALID_ARGUMENT", "request_options cannot override model, messages or stream")
        if native_tools and (
            json_mode
            or self.request_options.keys() & {"tools", "tool_choice", "response_format", "parallel_tool_calls"}
        ):
            raise E2EError("INVALID_ARGUMENT", "native_tools owns the model tool and response options")
        canonical(self.request_options)

    def _build_rules_and_options(
        self,
        payload: dict[str, Any],
        screenshot: str | None,
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any], bool]:
        kind = payload.get("kind")
        if payload.get("explore"):
            rules = _EXPLORE_RULES
        elif kind in _JUDGMENT_OUTPUT:
            rules = _JUDGMENT_RULES + _JUDGMENT_OUTPUT[kind]
        else:
            rules = RULES
            if self.supports_vision and (screenshot or payload.get("vision_mode") == "on_demand"):
                rules += _VISUAL_RULES
        tools = _decision_tools(payload) if self.native_tools else []
        wire_options = dict(self.request_options)
        batch_tools = False
        if tools:
            thinking = wire_options.get("thinking")
            remembered_auto = (self.endpoint, self.model) in _AUTO_TOOL_CHOICE
            choice = (
                "auto"
                if (remembered_auto or (isinstance(thinking, dict) and thinking.get("type") == "enabled"))
                else "required"
            )
            wire_options.update(tools=tools, tool_choice=choice)
            batch_tools = kind == "act" and not payload.get("single_action") and not payload.get("force_conclude")
            tool_rule = (
                "You may call web_action up to eight times for actions on the same screen. Use one call to conclude. "
                if batch_tools
                else "Call exactly one of the supplied functions. "
            )
            rules = (
                tool_rule
                + "The JSON examples below describe the decision to send as that function's arguments. "
                + "complete_step implies done=true. "
                + rules.replace(" Return ONE JSON object, no markdown.", "", 1)
            )
        return rules, tools, wire_options, batch_tools

    _prepare_stateful_turn = staticmethod(_prepare_stateful_turn_helper)
    _prepare_observation_turn = staticmethod(_prepare_observation_turn_helper)
    _apply_budget_limit = staticmethod(_apply_budget_limit_helper)
    _finalize_response_state = staticmethod(_finalize_response_state_helper)

    def _build_request_document(
        self,
        payload: dict[str, Any],
        wire_payload: dict[str, Any],
        screenshot: str | None,
        rules: str,
        wire_options: dict[str, Any],
        preview: Any,
    ) -> tuple[dict[str, Any], Any]:
        content: Any = _wire_content(wire_payload)
        if screenshot:
            if not self.supports_vision:
                raise E2EError(
                    "INVALID_ARGUMENT",
                    "configured model does not accept images; disable vision or choose a vision model",
                )
            content = [
                {"type": "text", "text": content},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + screenshot}},
            ]
        messages = [{"role": "system", "content": rules}]
        if preview is not None and preview.messages:
            messages.extend(preview.messages)
        messages.append({"role": "user", "content": content})
        document = {**wire_options, "model": self.model, "messages": messages}
        if self.json_mode:
            document["response_format"] = {"type": "json_object"}
            if payload.get("kind") == "extract" and isinstance(payload.get("schema"), dict) and payload["schema"]:
                document["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "e2e_extraction", "schema": _schema_envelope(payload["schema"])},
                }
        document = apply_provider_hints(document, model=self.model, endpoint=self.endpoint, system_prompt=rules)
        return document, content

    def _send_with_compatibility_fallback(
        self,
        document: dict[str, Any],
        timeout: float,
        tools: list[dict[str, Any]],
        wire_options: dict[str, Any],
        wire_trace: dict[str, Any] | None,
    ) -> bytes:
        body = canonical(document).encode()
        request_end = time.monotonic() + timeout
        headers = model_request_headers(self.headers, self.api_key)

        def post(data: bytes, *, first: bool = False) -> bytes:
            if wire_trace is not None:
                wire_trace["input"] = {
                    "prompt": document["messages"],
                    "tools": document.get("tools"),
                    "toolChoice": document.get("tool_choice"),
                }
            remaining = request_end - time.monotonic()
            if remaining <= 0:
                raise StepTimeout("STEP_TIMEOUT", "model request deadline elapsed")
            return self._post(data, headers, timeout if first else remaining)

        try:
            return post(body, first=True)
        except E2EError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            status = details.get("status")
            provider_text = details.get("body", "")
            forced_choice = wire_options.get("tool_choice") not in (None, "auto", "none")
            if tools and forced_choice and is_forced_tool_choice_rejected(status, provider_text):
                _AUTO_TOOL_CHOICE.add((self.endpoint, self.model))
                document["tool_choice"] = "auto"
                return post(canonical(document).encode())
            if document.get("response_format", {}).get("type") == "json_schema" and is_structured_format_rejected(
                status, provider_text
            ):
                document["response_format"] = {"type": "json_object"}
                return post(canonical(document).encode())
            raise

    def _parse_completion_response(
        self,
        wire: bytes,
        document: dict[str, Any],
        payload: dict[str, Any],
        tools: list[dict[str, Any]],
        batch_tools: bool,
        metrics: dict[str, Any] | None,
        step_sink: Any,
        wire_trace: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]]:
        if len(wire) > 1048576:
            raise E2EError("MODEL_OUTPUT_INVALID", "model response exceeds 1 MiB")
        data = json.loads(wire)
        if wire_trace is not None:
            wire_trace["output"] = data
        if metrics is not None and isinstance(data, dict):
            _record_usage(metrics, data.get("usage"), self.price_per_mtok)
        choice = data["choices"][0]
        if not isinstance(choice, dict):
            raise ValueError("choice must be an object")
        if choice.get("finish_reason") == "length":
            raise E2EError("MODEL_OUTPUT_INVALID", "provider output was truncated; increase max_tokens")
        if choice.get("finish_reason") == "content_filter":
            raise E2EError("MODEL_REFUSED", "provider refused the request")
        if choice.get("finish_reason") == "error":
            raise E2EError("MODEL_PROVIDER_FAILED", "provider returned finish_reason='error'")
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError("message must be an object")
        if message.get("refusal"):
            raise E2EError("MODEL_REFUSED", "provider refused the request")
        reasoning = message.get("reasoning_content")
        if isinstance(reasoning, str) and reasoning.strip() and step_sink is not None:
            sink_row, redact = step_sink
            sink_row.reasoning = truncate_utf8(redact(reasoning.strip()), 600)
        if tools:
            silent_downgrade = (
                document.get("tool_choice") == "required"
                and not message.get("tool_calls")
                and isinstance(message.get("content"), str)
                and bool(message["content"].strip())
            )
            if silent_downgrade:
                _AUTO_TOOL_CHOICE.add((self.endpoint, self.model))
            result, reply = _tool_decision(
                message,
                tools,
                batch=batch_tools,
                allow_text=(document.get("tool_choice") == "auto" or silent_downgrade),
                force=bool(payload.get("force_conclude")),
            )
        else:
            raw_content = strip_json_fences(message["content"])
            result = json.loads(raw_content)
            assistant: dict[str, Any] = {"role": "assistant", "content": message["content"]}
            if isinstance(message.get("reasoning_content"), str):
                assistant["reasoning_content"] = message["reasoning_content"]
            reply = (assistant,)
        if not isinstance(result, dict):
            raise ValueError("not an object")
        return result, reply

    def complete(self, request: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        """Make one model call; failed or malformed responses are never cached."""
        payload = dict(request)
        screenshot = payload.pop("screenshot", None)
        if screenshot and not self.supports_vision:
            raise E2EError(
                "INVALID_ARGUMENT",
                "configured model does not accept images; disable vision or choose a vision model",
            )
        rules, tools, wire_options, batch_tools = self._build_rules_and_options(payload, screenshot)
        step = _model_step.get()
        metrics = step[0] if step else None
        native_browser = step[1] if step else False
        presenter = step[2] if step and len(step) > 2 else None
        history_total = step[3] if step and len(step) > 3 else len(payload.get("history") or [])
        step_limit = step[4] if step and len(step) > 4 else None
        step_sink = step[5] if step and len(step) > 5 else None
        wire_trace = step[6] if step and len(step) > 6 else None
        limits = [value for value in (self.max_input_tokens, step_limit) if value is not None]
        limit = min(limits) if limits else None

        view = payload.get("observation")
        wire_payload, preview, aliases, compact, rules = self._prepare_observation_turn(
            payload, screenshot, rules, wire_options, limit, native_browser, presenter, history_total
        )
        wire_payload = self._apply_budget_limit(
            payload, wire_payload, view, compact, preview, aliases, rules, screenshot, wire_options, limit
        )
        if metrics is not None and isinstance(view, dict):
            sent = wire_payload.get("observation", view)
            metrics["observation_bytes"] = metrics.get("observation_bytes", 0) + len(canonical(sent).encode())
        document, content = self._build_request_document(payload, wire_payload, screenshot, rules, wire_options, preview)
        wire = self._send_with_compatibility_fallback(document, timeout, tools, wire_options, wire_trace)
        try:
            result, reply = self._parse_completion_response(
                wire, document, payload, tools, batch_tools, metrics, step_sink, wire_trace
            )
            return self._finalize_response_state(
                result, reply, view, wire_payload, content, preview, presenter, aliases, history_total, step_sink
            )
        except (ValueError, KeyError, IndexError, TypeError):
            raise E2EError(
                "MODEL_OUTPUT_INVALID",
                "provider did not return a single valid tool decision"
                if tools
                else "provider did not return a JSON decision object",
            ) from None

    def _post(self, body: bytes, headers: dict[str, str], timeout: float) -> bytes:
        """Send one request, retrying transport failures within the caller's deadline."""
        return post_json_with_retries(
            endpoint=self.endpoint,
            body=body,
            headers=headers,
            timeout=timeout,
            adapter_timeout=self.timeout,
            stall_seconds=self.STALL_SECONDS,
            max_retries=self.MAX_TRANSPORT_RETRIES,
            is_overflow=is_context_overflow,
            opener=urlopen,
            sleeper=time.sleep,
        )


class DeepSeekExecutor(ChatCompletionsExecutor):
    """DeepSeek transport with environment defaults and optional image support."""

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 60,
        thinking: bool = False,
        supports_vision: bool | None = None,
        request_options: dict[str, Any] | None = None,
        max_input_tokens: int | None = None,
        price_per_mtok: tuple[float, float] | tuple[float, float, float] | None = None,
        native_tools: bool = False,
    ):
        settings = _DeepSeekSettings.resolve(
            model=model,
            api_key=api_key,
            base_url=base_url,
            supports_vision=supports_vision,
        )
        options = {"thinking": {"type": "enabled" if thinking else "disabled"}, **(request_options or {})}
        super().__init__(
            endpoint=settings.base_url.rstrip("/") + "/chat/completions",
            model=settings.model,
            api_key=settings.api_key,
            timeout=timeout,
            json_mode=not native_tools,
            native_tools=native_tools,
            request_options=options,
            supports_vision=settings.supports_vision,
            max_input_tokens=max_input_tokens,
            price_per_mtok=price_per_mtok,
        )
