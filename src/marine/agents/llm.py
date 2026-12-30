"""The LLM behind one small interface. Provider is a config choice, not an architecture
choice: the model only plans and explains (CLAUDE.md rule 1), so swapping it changes nothing
about what the system decides.

Providers: Gemini (free tier — the default), Anthropic (optional), Ollama (local, offline),
and `none`, which raises `LLMUnavailable` so callers fall back to deterministic templates.
Structured output is done the portable way: schema in the prompt, `pydantic` validation on
the way out, one retry with the validation error. Works identically on every provider.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from marine import net
from marine.agents import reuse
from marine.config import settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(Exception):
    """No provider configured, or the provider failed. Callers degrade, never crash."""


class LLM(Protocol):
    name: str

    async def complete(
        self, system: str, user: str, *, json_mode: bool = False, max_tokens: int = 1024
    ) -> str: ...

    def stream(self, system: str, user: str, *, max_tokens: int = 1024) -> AsyncIterator[str]: ...


# -- Gemini (REST; no SDK dependency) -------------------------------------------------------


# Free-tier quotas are per model per day. When one model is exhausted (429) or overloaded
# (503) it is parked until Google says it may be retried, and the next model in the list is
# used — so one spent quota cannot take the whole assistant down mid-demo. Process-wide, so
# the API server stops hitting a dead model on every request.
_PARKED: dict[str, float] = {}  # model -> time.monotonic() after which it may be tried again
# The model that answered when the first one kept someone waiting. It is asked first for a while,
# so that the next step of the same question, and the next question, do not wait again.
_QUICKER: dict[str, float] = {}  # model -> time.monotonic() until which it goes first
QUICKER_S = 300.0
# After every model stayed silent, the same question does not wait for them a second time.
SILENT_S = 30.0
CONNECT_S = 4.0
# Models that reject thinkingConfig {thinkingBudget: 0} with 400 INVALID_ARGUMENT (the
# flash-lite family does). Learned on first refusal, then omitted for that model.
_NO_THINKING_CONFIG: set[str] = {"gemini-3.5-flash-lite"}
_RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')
_FALLBACK_STATUSES = (429, 503)


def _park(model: str, status: int, body: str) -> None:
    m = _RETRY_DELAY.search(body)
    secs = float(m.group(1)) if m else 60.0
    _PARKED[model] = time.monotonic() + secs
    log.warning("gemini %s returned %d; parked for %.0f s, falling back", model, status, secs)


class GeminiLLM:
    reuse = True  # agents/reuse.py
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        thinking: bool = False,
        fallbacks: tuple[str, ...] | list[str] = (),
    ):
        self.api_key, self.model, self.thinking = api_key, model, thinking
        self.models = [model] + [f for f in fallbacks if f and f != model]
        self.transport: httpx.AsyncBaseTransport | None = None  # tests inject a mock here
        self._silent_until = 0.0

    def _url(self, model: str, method: str) -> str:
        return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:{method}"

    def _candidates(self) -> list[str]:
        now = time.monotonic()
        live = [m for m in self.models if _PARKED.get(m, 0.0) <= now]
        live.sort(key=lambda m: _QUICKER.get(m, 0.0) <= now)  # stable: the rest keep their order
        # Everything parked: still try the primary, so the caller gets the real error.
        return live or self.models[:1]

    def _client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(settings.llm_deadline_s, connect=CONNECT_S)
        return httpx.AsyncClient(timeout=timeout, transport=self.transport, verify=net.tls())

    def _body(self, model: str, system: str, user: str, json_mode: bool, max_tokens: int) -> dict:
        cfg: dict = {"maxOutputTokens": max_tokens, "temperature": 0.2}
        if json_mode:
            cfg["responseMimeType"] = "application/json"
        if not self.thinking and model not in _NO_THINKING_CONFIG:
            cfg["thinkingConfig"] = {"thinkingBudget": 0}
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": cfg,
        }

    def _check_reachable(self) -> None:
        """Fail at once if the API host failed to connect moments ago (marine.net breaker), or
        if every model stayed silent earlier in this question."""
        skipped = net.skip_reason(self._url(self.models[0], "streamGenerateContent"))
        if skipped:
            raise LLMUnavailable(f"gemini: host unreachable ({skipped})")
        if time.monotonic() < self._silent_until:
            raise LLMUnavailable("gemini: no model answered moments ago")

    async def _words(
        self, model: str, system: str, user: str, json_mode: bool, max_tokens: int
    ) -> AsyncIterator[str]:
        """One model's reply, piece by piece. Raises LLMUnavailable if the model refuses."""
        url = self._url(model, "streamGenerateContent") + "?alt=sse"
        while True:
            sent = self._body(model, system, user, json_mode, max_tokens)
            async with (
                self._client() as c,
                c.stream("POST", url, headers={"x-goog-api-key": self.api_key}, json=sent) as r,
            ):
                net.record_success(url)
                if r.status_code == 200:
                    async for line in r.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        try:
                            parts = json.loads(line[6:])["candidates"][0]["content"]["parts"]
                        except (KeyError, IndexError, ValueError):
                            continue
                        for p in parts:
                            if p.get("text"):
                                yield p["text"]
                    return
                body = (await r.aread()).decode(errors="ignore")
            if (
                r.status_code == 400
                and "thinkingConfig" in sent["generationConfig"]
                and "invalid argument" in body.lower()
            ):
                _NO_THINKING_CONFIG.add(model)
                log.warning("gemini %s rejects thinkingConfig; resending without it", model)
                continue
            if r.status_code in _FALLBACK_STATUSES:
                _park(model, r.status_code, body)
            raise LLMUnavailable(f"{model}: HTTP {r.status_code} {body[:200]}")

    async def _first_to_answer(
        self, system: str, user: str, *, json_mode: bool, max_tokens: int
    ) -> AsyncIterator[str]:
        """The reply of whichever model starts talking first. The next model is asked when one
        refuses; all the others as well when one has said nothing for `llm_first_word_s`."""
        self._check_reachable()
        net.tls()  # the first time this takes a second, which is not the model's fault
        t0 = time.monotonic()
        deadline = t0 + settings.llm_deadline_s
        todo = self._candidates()
        # What is heard: (request number, piece of text | None at the end | what went wrong)
        said: asyncio.Queue[tuple[int, str | None | Exception]] = asyncio.Queue()
        asked: list[str] = []  # request number -> model
        listening: dict[int, asyncio.Task] = {}

        async def listen(n: int) -> None:
            try:
                async for text in self._words(asked[n], system, user, json_mode, max_tokens):
                    said.put_nowait((n, text))
                said.put_nowait((n, None))
            except Exception as e:  # noqa: BLE001 — handed to the question that is waiting
                said.put_nowait((n, e))

        def ask(model: str) -> float:
            asked.append(model)
            listening[len(asked) - 1] = asyncio.create_task(listen(len(asked) - 1))
            return time.monotonic() + settings.llm_first_word_s

        failed, kept_waiting = "", False
        try:
            patience = ask(todo.pop(0))
            while True:  # until one of them says its first word
                left = (deadline if kept_waiting else patience) - time.monotonic()
                try:
                    n, text = await asyncio.wait_for(said.get(), max(0.0, left))
                except TimeoutError:
                    log.warning("gemini: no word yet from %s", ", ".join(asked))
                    if kept_waiting:
                        self._silent_until = time.monotonic() + SILENT_S
                        raise LLMUnavailable(
                            f"gemini: no answer in {settings.llm_deadline_s:g} s {failed}".rstrip()
                        ) from None
                    kept_waiting = True
                    # With no other model left the same one is asked again: one request can hang
                    # while the next is answered at once.
                    for model in todo or asked[-1:]:
                        ask(model)
                    todo = []
                    continue
                if isinstance(text, str):
                    break
                if isinstance(text, net.CONNECT_ERRORS):  # the same host serves every model
                    net.record_failure(self._url(asked[n], ""), text)
                    raise LLMUnavailable(f"gemini: {type(text).__name__}") from text
                failed = (
                    f"({asked[n]}: {type(text).__name__ if text else 'empty reply'} {text or ''})"
                )
                del listening[n]
                if todo:
                    patience = ask(todo.pop(0))
                elif not listening:
                    raise LLMUnavailable(f"gemini: every model unavailable {failed}")

            self.model = asked[n]
            if kept_waiting:
                _QUICKER.clear()
                _QUICKER[self.model] = time.monotonic() + QUICKER_S
            for other, task in listening.items():
                if other != n:
                    task.cancel()
            log.info("gemini %s first word %d ms", self.model, (time.monotonic() - t0) * 1000)
            while True:  # the rest of its reply
                yield text
                speaker = None
                while speaker != n:
                    try:
                        speaker, text = await asyncio.wait_for(said.get(), settings.llm_stall_s)
                    except TimeoutError:
                        raise LLMUnavailable(f"gemini: {self.model} stopped mid-reply") from None
                if text is None:
                    return
                if isinstance(text, Exception):
                    raise LLMUnavailable(f"gemini: {type(text).__name__} mid-reply") from text
        finally:
            for task in listening.values():
                task.cancel()
            await asyncio.gather(*listening.values(), return_exceptions=True)

    async def complete(self, system, user, *, json_mode=False, max_tokens=1024) -> str:
        words = self._first_to_answer(system, user, json_mode=json_mode, max_tokens=max_tokens)
        return "".join([w async for w in words])

    async def stream(self, system, user, *, max_tokens=1024) -> AsyncIterator[str]:
        async for w in self._first_to_answer(system, user, json_mode=False, max_tokens=max_tokens):
            yield w


# -- Ollama (local, offline) ---------------------------------------------------------------


class OllamaLLM:
    name = "ollama"

    def __init__(self, url: str, model: str):
        self.url, self.model = url.rstrip("/"), model

    async def complete(self, system, user, *, json_mode=False, max_tokens=1024) -> str:
        body = {
            "model": self.model,
            "stream": False,
            "options": {"temperature": 0.2, "num_predict": max_tokens},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if json_mode:
            body["format"] = "json"
        try:
            async with httpx.AsyncClient(timeout=settings.llm_timeout_s * 3, verify=net.tls()) as c:
                r = await c.post(f"{self.url}/api/chat", json=body)
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"ollama: {type(e).__name__} (is `ollama serve` running?)") from e
        if r.status_code != 200:
            raise LLMUnavailable(f"ollama: HTTP {r.status_code}")
        return r.json()["message"]["content"]

    async def stream(self, system, user, *, max_tokens=1024) -> AsyncIterator[str]:
        body = {
            "model": self.model,
            "stream": True,
            "options": {"temperature": 0.2, "num_predict": max_tokens},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        try:
            async with httpx.AsyncClient(timeout=settings.llm_timeout_s * 3, verify=net.tls()) as c:
                async with c.stream("POST", f"{self.url}/api/chat", json=body) as r:
                    async for line in r.aiter_lines():
                        if line:
                            yield json.loads(line).get("message", {}).get("content", "")
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"ollama stream: {type(e).__name__}") from e


# -- Anthropic (optional; paid) ------------------------------------------------------------


class AnthropicLLM:
    name = "anthropic"

    def __init__(self, api_key: str, model: str):
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover
            raise LLMUnavailable("anthropic SDK not installed: uv sync --extra anthropic") from e
        self.client = anthropic.AsyncAnthropic(api_key=api_key, timeout=settings.llm_timeout_s)
        self.model = model

    async def complete(self, system, user, *, json_mode=False, max_tokens=1024) -> str:
        import anthropic

        if json_mode:
            system = system + "\n\nRespond with a single JSON object and nothing else."
        try:
            r = await self.client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except anthropic.APIError as e:
            raise LLMUnavailable(f"anthropic: {type(e).__name__}") from e
        return "".join(b.text for b in r.content if b.type == "text")

    async def stream(self, system, user, *, max_tokens=1024) -> AsyncIterator[str]:
        import anthropic

        try:
            async with self.client.messages.stream(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            ) as s:
                async for text in s.text_stream:
                    yield text
        except anthropic.APIError as e:
            raise LLMUnavailable(f"anthropic stream: {type(e).__name__}") from e


# -- none ------------------------------------------------------------------------------------


class NoLLM:
    name = "none"

    async def complete(self, system, user, *, json_mode=False, max_tokens=1024) -> str:
        raise LLMUnavailable("no LLM provider configured (LLM_PROVIDER=none)")

    async def stream(self, system, user, *, max_tokens=1024) -> AsyncIterator[str]:
        raise LLMUnavailable("no LLM provider configured (LLM_PROVIDER=none)")
        yield ""  # pragma: no cover — makes this an async generator


# -- selection and structured output -------------------------------------------------------


def get_llm(provider: str | None = None, *, thinking: bool = False) -> LLM:
    p = (provider or settings.llm_provider).lower()
    if p == "auto":
        p = (
            "gemini"
            if settings.gemini_api_key
            else "anthropic"
            if settings.anthropic_api_key
            else "none"
        )
    if p == "gemini":
        if not settings.gemini_api_key:
            raise LLMUnavailable("GEMINI_API_KEY not set")
        fallbacks = [m.strip() for m in settings.gemini_fallback_models.split(",") if m.strip()]
        return GeminiLLM(
            settings.gemini_api_key, settings.gemini_model, thinking=thinking, fallbacks=fallbacks
        )
    if p == "anthropic":
        if not settings.anthropic_api_key:
            raise LLMUnavailable("ANTHROPIC_API_KEY not set")
        return AnthropicLLM(settings.anthropic_api_key, settings.anthropic_model)
    if p == "ollama":
        return OllamaLLM(settings.ollama_url, settings.ollama_model)
    return NoLLM()


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def extract_json(text: str) -> dict:
    """Tolerate code fences and leading prose; find the first {...} object."""
    text = _FENCE.sub("", text.strip())
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in response")
    depth = 0
    for i, ch in enumerate(text[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError("unterminated JSON object")


async def complete_structured(
    llm: LLM, system: str, user: str, model: type[T], *, max_tokens: int = 1024
) -> T:
    """Schema-in-prompt structured output with pydantic validation and one corrective retry.
    A malformed plan fails loudly here, at the boundary — never as a wrong number downstream."""
    schema = json.dumps(model.model_json_schema(), ensure_ascii=False)
    sys_full = f"{system}\n\nReturn ONLY a JSON object matching this JSON Schema:\n{schema}"
    key = ("read", model.__name__, sys_full, user)
    same = getattr(llm, "reuse", False)
    if same and (text := reuse.find(key)):
        return model.model_validate(extract_json(text))
    text = await llm.complete(sys_full, user, json_mode=True, max_tokens=max_tokens)
    try:
        out = model.model_validate(extract_json(text))
        if same:
            reuse.keep(key, text)
        return out
    except (ValidationError, ValueError) as first:
        log.warning("structured output invalid, retrying once: %s", str(first)[:200])
        fix = (
            f"{user}\n\nYour previous reply was invalid: {str(first)[:600]}\n"
            "Reply again with a corrected JSON object only."
        )
        text = await llm.complete(sys_full, fix, json_mode=True, max_tokens=max_tokens)
        try:
            return model.model_validate(extract_json(text))
        except (ValidationError, ValueError) as second:
            raise LLMUnavailable(
                f"{llm.name}: structured output failed twice: {second}"
            ) from second
