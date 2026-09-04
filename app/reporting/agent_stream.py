"""Helpers for forwarding native Pydantic AI output events to HTTP streams."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai import Agent, AgentRunResultEvent, PartDeltaEvent, PartStartEvent
from pydantic_ai.messages import (
    NativeToolCallPart,
    OutputToolCallEvent,
    OutputToolResultEvent,
    RetryPromptPart,
    TextPart,
    TextPartDelta,
    ToolCallPart,
    ToolCallPartDelta,
)


TextStreamCallback = Callable[[str], Awaitable[None] | None]


@dataclass
class _JsonStringValue:
    decoded: str = ""
    prefix_sent: bool = False
    is_value: bool = False
    is_list_item: bool = False
    key: str | None = None
    unicode_digits: str | None = None
    pending_high_surrogate: str | None = None


@dataclass
class _JsonOutputScanner:
    """Extract user-facing string values from a streamed output-tool JSON call.

    The report agents intentionally use structured Pydantic output.  Providers
    therefore stream the final answer as JSON tool arguments rather than as a
    plain TextPart.  This scanner removes the JSON envelope as it arrives while
    retaining the actual model-generated prose for the live preview.
    """

    raw: str = ""
    position: int = 0
    stack: list[str] = field(default_factory=list)
    expecting: list[str] = field(default_factory=list)
    current_key: list[str | None] = field(default_factory=list)
    string: _JsonStringValue | None = None
    escaped: bool = False
    emitted_values: int = 0

    _SKIP_KEYS = frozenset({"evidence_ids", "item_ids", "source_id"})

    def feed(self, fragment: str) -> list[str]:
        if not fragment:
            return []
        self.raw += fragment
        emitted: list[str] = []
        while self.position < len(self.raw):
            character = self.raw[self.position]
            if self.string is not None:
                self._consume_string_character(character, emitted)
                self.position += 1
                continue

            if character.isspace():
                self.position += 1
                continue

            if character == ",":
                if self.expecting:
                    self.expecting[-1] = "key" if self.stack[-1:] == ["{"] else "value"
                self.position += 1
                continue

            if character == '"':
                self._start_string()
                self.position += 1
                continue

            if character in "[{":
                self.stack.append(character)
                self.expecting.append("key" if character == "{" else "value")
                self.current_key.append(None)
                self.position += 1
                continue

            if character in "]}":
                if self.stack:
                    self.stack.pop()
                    self.expecting.pop()
                    self.current_key.pop()
                self.position += 1
                continue

            if character == ":":
                if self.expecting:
                    self.expecting[-1] = "value"
                self.position += 1
                continue

            # Numbers, booleans and null do not contain report prose.  Skip
            # them until a structural character lets us resume parsing.
            self.position += 1
        return emitted

    def _start_string(self) -> None:
        parent = self.stack[-1] if self.stack else None
        expectation = self.expecting[-1] if self.expecting else "value"
        is_key = parent == "{" and expectation == "key"
        is_value = not is_key
        key = self.current_key[-1] if self.current_key else None
        self.string = _JsonStringValue(
            is_value=is_value,
            is_list_item=(
                (parent == "[" and expectation == "value")
                or key == "claim"
            ),
            key=key,
        )
        self.escaped = False

    def _consume_string_character(self, character: str, emitted: list[str]) -> None:
        assert self.string is not None

        if self.string.unicode_digits is not None:
            if character in "0123456789abcdefABCDEF":
                self.string.unicode_digits += character
                if len(self.string.unicode_digits) == 4:
                    decoded = chr(int(self.string.unicode_digits, 16))
                    self.string.unicode_digits = None
                    self._append_decoded(decoded, emitted)
            else:
                # Keep the scanner moving if a provider emits malformed JSON;
                # the final Pydantic validation will still reject the output.
                self.string.unicode_digits = None
            return

        if self.escaped:
            self.escaped = False
            if character == "u":
                self.string.unicode_digits = ""
                return
            decoded = {
                '"': '"',
                "\\": "\\",
                "/": "/",
                "b": "\b",
                "f": "\f",
                "n": "\n",
                "r": "\r",
                "t": "\t",
            }.get(character)
            if decoded is not None:
                self._append_decoded(decoded, emitted)
            else:
                self._append_decoded(character, emitted)
            return

        if character == '"' and not self.escaped:
            if self.string.is_value:
                if self.expecting:
                    self.expecting[-1] = "after_value"
            elif self.stack and self.stack[-1] == "{" and self.expecting:
                self.current_key[-1] = self.string.decoded
                self.expecting[-1] = "after_key"
            self.string = None
            self.escaped = False
            return

        if character == "\\" and not self.escaped:
            self.escaped = True
            return

        self._append_decoded(character, emitted)

    def _append_decoded(self, value: str, emitted: list[str]) -> None:
        assert self.string is not None
        if not value:
            return

        # ``chr(0xd800)`` and ``chr(0xdc00)`` are produced while decoding
        # JSON ``\\uXXXX`` escapes.  Keep the high surrogate pending until
        # the low surrogate arrives, including when the two escapes are split
        # across provider chunks.  Replace the already stored code unit rather
        # than appending it twice.
        if self.string.pending_high_surrogate is not None:
            high = ord(self.string.pending_high_surrogate)
            low = ord(value[0])
            if 0xDC00 <= low <= 0xDFFF:
                value = chr(0x10000 + ((high - 0xD800) << 10) + low)
                self.string.decoded = self.string.decoded[:-1]
            self.string.pending_high_surrogate = None

        self.string.decoded += value
        if not self.string.is_value or self.string.key in self._SKIP_KEYS:
            return

        if len(value) == 1 and 0xD800 <= ord(value) <= 0xDBFF:
            self.string.pending_high_surrogate = value
            return
        if len(value) == 1 and 0xDC00 <= ord(value) <= 0xDFFF:
            return
        if not self.string.prefix_sent:
            emitted.append("\n- " if self.string.is_list_item else "\n\n")
            self.string.prefix_sent = True
        emitted.append(value)
        self.emitted_values += 1

@dataclass
class _ModelTextForwarder:
    callback: TextStreamCallback
    # Most report streams wait until the structured output has passed
    # validation before emitting anything. News analysis opts into provisional
    # deltas so the UI can show the first readable sentence while the model is
    # still filling the final-result tool call. The validated result remains
    # authoritative at the end of the run.
    stream_deltas: bool = False
    output_part_indexes: set[int] = field(default_factory=set)
    output_scanners: dict[int, _JsonOutputScanner] = field(default_factory=dict)
    output_dict_values: dict[int, dict[str, Any]] = field(default_factory=dict)
    output_dict_snapshots: dict[int, dict[tuple[str | int, ...], str]] = field(default_factory=dict)
    tool_names: dict[int, str] = field(default_factory=dict)
    tool_call_ids: dict[int, str] = field(default_factory=dict)
    pending_output_parts: dict[int, list[str]] = field(default_factory=dict)

    async def consume(self, event: object) -> None:
        if isinstance(event, PartStartEvent):
            await self._consume_part_start(event)
            if self.stream_deltas:
                await self._flush_output_index(event.index)
        elif isinstance(event, PartDeltaEvent):
            await self._consume_part_delta(event)
            if self.stream_deltas:
                await self._flush_output_index(event.index)
        elif isinstance(event, OutputToolCallEvent):
            if event.args_valid is False:
                self._discard_output(event.part.tool_call_id)
            elif event.args_valid is True:
                await self._flush_output(event.part.tool_call_id)
        elif isinstance(event, OutputToolResultEvent) and isinstance(event.part, RetryPromptPart):
            self._discard_output(event.part.tool_call_id)

    async def _consume_part_start(self, event: PartStartEvent) -> None:
        part = event.part
        if isinstance(part, TextPart):
            # The report agents use structured output.  Plain text parts can
            # be reasoning, tool chatter, or an invalid retry attempt; only
            # the final structured output is safe to show in the briefing.
            return
        if not isinstance(part, (ToolCallPart, NativeToolCallPart)):
            return

        self.tool_names[event.index] = part.tool_name
        self.tool_call_ids[event.index] = part.tool_call_id
        self.output_part_indexes.discard(event.index)
        self.output_scanners.pop(event.index, None)
        self.output_dict_values.pop(event.index, None)
        self.output_dict_snapshots.pop(event.index, None)
        self.pending_output_parts[event.index] = []
        if part.tool_name != "final_result":
            return

        self.output_part_indexes.add(event.index)
        # A validation retry starts a new model response and some providers
        # use a new numeric part index.  Only the latest final-result attempt
        # may reach the preview; stale candidates are never flushed together
        # with the accepted result.
        for other_index, parts in self.pending_output_parts.items():
            if other_index != event.index:
                parts.clear()
        if isinstance(part.args, str):
            scanner = _JsonOutputScanner()
            self.output_scanners[event.index] = scanner
            self._queue_parts(event.index, scanner.feed(part.args))
        elif isinstance(part.args, dict):
            self._consume_dict_delta(event.index, part.args)

    async def _consume_part_delta(self, event: PartDeltaEvent) -> None:
        delta = event.delta
        if isinstance(delta, TextPartDelta):
            # See the TextPart note above: do not leak non-structured model
            # output into the user-facing report stream.
            return
        if not isinstance(delta, ToolCallPartDelta):
            return

        if delta.tool_name_delta:
            self.tool_names[event.index] = (
                self.tool_names.get(event.index, "") + delta.tool_name_delta
            )
        if delta.tool_call_id:
            self.tool_call_ids[event.index] = delta.tool_call_id
        if self.tool_names.get(event.index) == "final_result":
            self.output_part_indexes.add(event.index)
        if event.index not in self.output_part_indexes:
            return

        if isinstance(delta.args_delta, str):
            scanner = self.output_scanners.setdefault(event.index, _JsonOutputScanner())
            self._queue_parts(event.index, scanner.feed(delta.args_delta))
        elif isinstance(delta.args_delta, dict):
            self._consume_dict_delta(event.index, delta.args_delta)

    def _consume_dict_delta(
        self,
        index: int,
        delta: dict[str, Any],
    ) -> None:
        current = self.output_dict_values.setdefault(index, {})
        _merge_output_dict(current, delta)
        current_values = _flatten_output_leaves(current)
        previous_values = self.output_dict_snapshots.setdefault(index, {})
        chunks: list[str] = []
        for path, value in current_values.items():
            previous = previous_values.get(path, "")
            if value == previous:
                continue
            if previous and value.startswith(previous):
                chunks.append(value[len(previous):])
            else:
                chunks.extend(_flatten_output_values(value, key=_path_key(path)))
            previous_values[path] = value
        self._queue_parts(index, chunks)

    def _queue_parts(self, index: int, parts: list[str]) -> None:
        self.pending_output_parts.setdefault(index, []).extend(parts)

    def _discard_output(self, tool_call_id: str | None) -> None:
        # Output-tool events expose the call id, while part events expose the
        # numeric index.  The id is enough for the common provider path; the
        # fallback clears the only pending attempt when a custom provider does
        # not assign an id consistently.
        if tool_call_id is None:
            for parts in self.pending_output_parts.values():
                parts.clear()
            return
        for index, parts in self.pending_output_parts.items():
            if (
                self.tool_names.get(index) == "final_result"
                and self.tool_call_ids.get(index) == tool_call_id
            ):
                parts.clear()

    async def _flush_output(self, tool_call_id: str | None) -> None:
        for index, parts in list(self.pending_output_parts.items()):
            if (
                self.tool_names.get(index) != "final_result"
                or (tool_call_id is not None and self.tool_call_ids.get(index) != tool_call_id)
            ):
                continue
            pending = list(parts)
            parts.clear()
            await self._emit_parts(pending)

    async def _flush_output_index(self, index: int) -> None:
        """Emit only one final-result part's pending preview deltas."""
        if self.tool_names.get(index) != "final_result":
            return
        parts = self.pending_output_parts.get(index)
        if not parts:
            return
        pending = list(parts)
        parts.clear()
        await self._emit_parts(pending)

    async def flush_all(self) -> None:
        for index, parts in list(self.pending_output_parts.items()):
            if self.tool_names.get(index) != "final_result":
                continue
            pending = list(parts)
            parts.clear()
            await self._emit_parts(pending)

    async def _emit_parts(self, parts: list[str]) -> None:
        for part in parts:
            await self._emit(part)

    async def _emit(self, text: str) -> None:
        if not text:
            return
        result = self.callback(text)
        if result is not None:
            await result


def _flatten_output_values(value: Any, *, key: str | None = None) -> list[str]:
    if isinstance(value, str):
        if key in _JsonOutputScanner._SKIP_KEYS:
            return []
        return [
            "\n- " if key in {"key_points", "external_findings", "claim"} else "\n\n",
            value,
        ]
    if isinstance(value, list):
        chunks: list[str] = []
        for item in value:
            chunks.extend(_flatten_output_values(item, key=key))
        return chunks
    if isinstance(value, dict):
        chunks = []
        for item_key, item_value in value.items():
            chunks.extend(_flatten_output_values(item_value, key=item_key))
        return chunks
    return []


def _merge_output_dict(target: dict[str, Any], delta: dict[str, Any]) -> None:
    """Merge incremental structured-output arguments without dropping fields."""
    for key, value in delta.items():
        existing = target.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            _merge_output_dict(existing, value)
        else:
            target[key] = value


def _flatten_output_leaves(
    value: Any,
    *,
    path: tuple[str | int, ...] = (),
) -> dict[tuple[str | int, ...], str]:
    if isinstance(value, str):
        if any(part in _JsonOutputScanner._SKIP_KEYS for part in path if isinstance(part, str)):
            return {}
        return {path: value}
    if isinstance(value, list):
        result: dict[tuple[str | int, ...], str] = {}
        for index, item in enumerate(value):
            result.update(_flatten_output_leaves(item, path=path + (index,)))
        return result
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            result.update(_flatten_output_leaves(item, path=path + (str(key),)))
        return result
    return {}


def _path_key(path: tuple[str | int, ...]) -> str | None:
    for part in reversed(path):
        if isinstance(part, str):
            return part
    return None


async def run_agent_with_text_stream(
    agent: Agent,
    prompt: str,
    *,
    deps: object,
    on_text: TextStreamCallback,
    stream_deltas: bool = False,
) -> Any:
    """Run the configured agent with native model events and return its result.

    ``run_stream_events`` wraps the regular ``run`` path, so tools, output
    validation, and retry behavior remain unchanged.  Only the model's stream
    is additionally exposed to the caller. ``stream_deltas`` is opt-in for
    surfaces that can label provisional text; the default keeps existing
    report streams validation-safe.
    """
    forwarder = _ModelTextForwarder(on_text, stream_deltas=stream_deltas)
    final_result = None
    async with agent.run_stream_events(prompt, deps=deps) as events:
        async for event in events:
            if isinstance(event, AgentRunResultEvent):
                await forwarder.flush_all()
                final_result = event.result
            else:
                await forwarder.consume(event)
    if final_result is None:
        raise RuntimeError("AI 流式调用结束，但没有返回最终结果")
    return final_result
