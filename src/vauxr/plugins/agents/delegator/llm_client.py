"""Bounded Ollama and OpenAI-compatible chat client for Fast Delegator."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

import aiohttp

log = logging.getLogger("vauxr.plugins.agents.delegator")

_MAX_RESPONSE_BYTES = 131072
_MAX_REPLY_CHARS = 32000
_MAX_TOOL_CALLS_PER_ROUND = 4
_MAX_ROUNDS = 4


@dataclass(frozen=True)
class RuntimeConfig:
    """Resolved model runtime configuration."""

    provider: str
    protocol: str
    endpoint: str
    model: str
    api_key: str | None = None


@dataclass(frozen=True)
class ToolDef:
    """One callable tool exposed to the front-end model."""

    name: str
    description: str
    parameters: Mapping[str, object]
    handler: Callable[[dict[str, object]], Awaitable[dict[str, object]]]

    def to_function_schema(self) -> dict[str, object]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": dict(self.parameters),
            },
        }


@dataclass(frozen=True)
class ModelTurn:
    """Parsed assistant turn returned by a chat completion endpoint."""

    message: dict[str, object]
    calls: list[dict[str, object]]
    reply: str


async def _response_json(response: aiohttp.ClientResponse) -> object:
    """Read response bytes while enforcing a bounded payload limit."""
    raw = bytearray()
    async for chunk in response.content.iter_chunked(16384):
        raw.extend(chunk)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise ValueError("Runtime response exceeds limit")
    return json.loads(raw)


def _uses_max_completion_tokens(provider: str, model_id: str) -> bool:
    if provider == "openai":
        return True
    lower = model_id.strip().lower()
    return lower.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))


def _extract_openai_text(raw_content: object) -> str:
    if raw_content is None:
        return ""
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for block in raw_content:
            if (
                isinstance(block, dict)
                and block.get("type") in ("text", "output_text")
                and isinstance(block.get("text"), str)
            ):
                parts.append(block["text"])
        return "".join(parts)
    raise ValueError("Malformed /chat/completions content")


async def _verify_ollama_local(session: aiohttp.ClientSession, base: str, model_name: str) -> None:
    async with session.post(
        base + "/api/show",
        json={"model": model_name},
        allow_redirects=False,
    ) as response:
        if response.status != 200:
            raise ValueError("Ollama /api/show failed")
        metadata = await _response_json(response)
        if not isinstance(metadata, dict):
            raise TypeError("Invalid /api/show response")
        if metadata.get("remote_host") or metadata.get("remote_model"):
            raise ValueError("Remote Ollama models are not permitted")


async def _call_ollama(
    session: aiohttp.ClientSession,
    base: str,
    config: RuntimeConfig,
    messages: list[dict[str, object]],
    tool_schemas: list[dict[str, object]],
) -> ModelTurn:
    payload: dict[str, object] = {
        "model": config.model,
        "stream": False,
        "think": False,
        "options": {"num_predict": 2048},
        "messages": messages,
    }
    if tool_schemas:
        payload["tools"] = tool_schemas
    async with session.post(base + "/api/chat", json=payload, allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError("Ollama /api/chat failed")
        result = await _response_json(response)
    if not isinstance(result, dict) or not isinstance(result.get("message"), dict):
        raise TypeError("Invalid /api/chat response")
    message = result["message"]
    calls = message.get("tool_calls", [])
    reply = message.get("content", "")
    if (
        result.get("done") is not True
        or not isinstance(calls, list)
        or len(calls) > _MAX_TOOL_CALLS_PER_ROUND
        or not isinstance(reply, str)
        or len(reply) > _MAX_REPLY_CHARS
    ):
        raise ValueError("Malformed /api/chat payload")
    return ModelTurn(message=message, calls=calls, reply=reply)


async def _call_openai(
    session: aiohttp.ClientSession,
    base: str,
    config: RuntimeConfig,
    messages: list[dict[str, object]],
    tool_schemas: list[dict[str, object]],
) -> ModelTurn:
    use_completion_tokens = _uses_max_completion_tokens(config.provider, config.model)
    token_key = "max_completion_tokens" if use_completion_tokens else "max_tokens"
    token_limit = 4096 if use_completion_tokens else 2048
    base_payload: dict[str, object] = {
        "model": config.model,
        "stream": False,
        "messages": messages,
    }
    if tool_schemas:
        base_payload["tools"] = tool_schemas
        if config.model.strip().lower().startswith(("gpt-5", "gpt-6")):
            base_payload["reasoning_effort"] = "none"
    url = (base + "/chat/completions") if base.endswith("/v1") else (base + "/v1/chat/completions")

    async def _post(req_payload: dict[str, object]) -> tuple[int, object | None]:
        async with session.post(url, json=req_payload, allow_redirects=False) as resp:
            if resp.status == 200:
                return 200, await _response_json(resp)
            if resp.status == 400:
                try:
                    return 400, await _response_json(resp)
                except (ValueError, json.JSONDecodeError):
                    return 400, None
            return resp.status, None

    req_payload = {**base_payload, token_key: token_limit}
    http_status, result = await _post(req_payload)
    if http_status == 400 and isinstance(result, dict):
        err_text = json.dumps(result).lower()
        retry_payload: dict[str, object] | None = None
        if "max_tokens" in err_text or "max_completion_tokens" in err_text:
            alt_key = "max_tokens" if token_key == "max_completion_tokens" else "max_completion_tokens"
            retry_payload = {**base_payload, alt_key: 2048}
        elif "reasoning_effort" in err_text:
            if "reasoning_effort" in req_payload:
                retry_payload = {k: v for k, v in req_payload.items() if k != "reasoning_effort"}
            else:
                retry_payload = {**req_payload, "reasoning_effort": "none"}
        if retry_payload is not None:
            http_status, result = await _post(retry_payload)
    if http_status != 200:
        log.warning("Fast Delegator OpenAI request failed with HTTP %d", http_status)
        raise ValueError("OpenAI /chat/completions failed")
    if not isinstance(result, dict):
        raise TypeError("Invalid /chat/completions response")
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise TypeError("Invalid /chat/completions choices")
    raw_message = choices[0].get("message")
    if not isinstance(raw_message, dict):
        raise TypeError("Invalid /chat/completions message")
    calls = raw_message.get("tool_calls") or []
    reply = _extract_openai_text(raw_message.get("content"))
    if (
        not isinstance(calls, list)
        or len(calls) > _MAX_TOOL_CALLS_PER_ROUND
        or not isinstance(reply, str)
        or len(reply) > _MAX_REPLY_CHARS
    ):
        raise ValueError("Malformed /chat/completions payload")
    message: dict[str, object] = {
        "role": "assistant",
        "content": reply if (reply or not calls) else None,
    }
    if calls:
        message["tool_calls"] = calls
    return ModelTurn(message=message, calls=calls, reply=reply)


async def _execute_tool_calls(
    calls: Sequence[dict[str, object]],
    tools_by_name: Mapping[str, ToolDef],
    protocol: str,
    check_owner: Callable[[], None],
) -> list[dict[str, object]]:
    tool_messages: list[dict[str, object]] = []
    for call in calls:
        check_owner()
        if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
            raise TypeError("Invalid tool call payload")
        function = call["function"]
        name = function.get("name")
        raw_args = function.get("arguments")
        try:
            if not isinstance(name, str) or name not in tools_by_name:
                raise ValueError("Unknown tool")
            if isinstance(raw_args, str):
                args = json.loads(raw_args) if raw_args.strip() else {}
            else:
                args = raw_args
            if not isinstance(args, dict):
                raise TypeError("Tool arguments must be an object")
            result = await tools_by_name[name].handler(args)
        except (ValueError, TypeError, KeyError, OSError, TimeoutError, json.JSONDecodeError) as err:
            log.warning("Fast Delegator tool %r failed (%s)", name, type(err).__name__)
            result = {"error": "Action unavailable; check state before retrying"}
        if protocol == "openai":
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(call.get("id", "")),
                    "content": json.dumps(result),
                }
            )
        else:
            tool_messages.append(
                {"role": "tool", "tool_name": str(name), "content": json.dumps(result)}
            )
    return tool_messages


async def run_chat_turn(
    *,
    config: RuntimeConfig,
    messages: list[dict[str, object]],
    tools: Sequence[ToolDef],
    check_owner: Callable[[], None],
) -> tuple[str | None, str]:
    """Execute up to 4 model/tool rounds and return ``(reply, phase)``.

    Returns ``(None, "tool_limit")`` when the model exhausts its tool rounds
    without producing a final text reply.
    """
    tools_by_name = {tool.name: tool for tool in tools}
    tool_schemas = [tool.to_function_schema() for tool in tools]
    headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
    base = config.endpoint.rstrip("/")
    phase = "metadata" if config.protocol == "ollama" else "model"

    async with (
        asyncio.timeout(90),
        aiohttp.ClientSession(
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=90),
            trust_env=False,
        ) as session,
    ):
        if config.protocol == "ollama":
            await _verify_ollama_local(session, base, config.model)

        working = list(messages)
        for round_index in range(_MAX_ROUNDS):
            check_owner()
            phase = "model"
            turn = (
                await _call_ollama(session, base, config, working, tool_schemas)
                if config.protocol == "ollama"
                else await _call_openai(session, base, config, working, tool_schemas)
            )
            check_owner()
            working.append(turn.message)
            if not turn.calls:
                if not turn.reply:
                    raise ValueError("Empty reply")
                return turn.reply, phase
            if round_index + 1 == _MAX_ROUNDS:
                break
            phase = "tools"
            working.extend(
                await _execute_tool_calls(turn.calls, tools_by_name, config.protocol, check_owner)
            )
    return None, "tool_limit"
