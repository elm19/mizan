"""HTTP client of the local language models, served by Ollama in a container (CP-02, plan CP-02, decision 1).

The copilot talks to Ollama's ``/api/chat`` over the standard library only (``urllib``): no framework such as
LangChain (decision 10), so the seeds, the token counts and the SEC-06 journal stay under the code's hand. The
client sends the generation options of decision 4, reads the text, the token counts and the durations of the
reply, and refuses a prompt that would not leave room for ``num_predict`` tokens, which Ollama would truncate
without a word (decision 4). ``running`` reads ``/api/ps`` to tell how much of a model sits in video memory.
``installed`` and ``capabilities`` read ``/api/tags`` and ``/api/show``, for the choice of a local model
(plan CP-02/ODO-08); neither loads a model.

Function calling (decision 14) goes through the same endpoint: ``chat`` sends the ``tools`` it is given and
reads the ``tool_calls`` of the reply. Errors are named: a model unreachable, a connection cut during its
reply or any other exception of ``http.client`` (an outage), a timeout, an HTTP status or a silent truncation
each raise their own exception, none of which carries a host, a header or a secret.
"""

import json
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from mizan_text2sql import config

DEFAULT_HOST = "http://127.0.0.1:11435"  # the container of decision 1, apart from the native server on 11434
NUM_CTX = 4096  # decision 4
NUM_PREDICT_SQL = 384  # decision 4, "SQL only" template
NUM_PREDICT_REASONING = 1024  # decision 4, "reasoning then SQL" template
DEFAULT_TIMEOUT = 300.0  # seconds; a 7B half on the CPU is slow, and five draws run in a row
# Characters per token, to estimate the prompt before the send. The exact guard is prompt_eval_count at return
# (decision 4): a tokenizer depends on the model, which the client does not hold.
CHARS_PER_TOKEN = 4


class LlmError(Exception):
    """Any failure of a call to Ollama."""


class LlmUnavailable(LlmError):
    """The model could not be reached, or cut or broke HTTP while its reply was read: an outage."""


class LlmTimeout(LlmError):
    """Ollama did not answer within the timeout."""


class LlmHTTPError(LlmError):
    """Ollama answered with a non-200 status."""


class PromptTooLong(LlmError):
    """The prompt, plus ``num_predict``, would exceed ``num_ctx``: refused before the send (decision 4)."""


class Truncated(LlmError):
    """``prompt_eval_count`` left no room for ``num_predict``: Ollama truncated the prompt (decision 4)."""


@dataclass(frozen=True)
class Options:
    """Generation options sent to Ollama (decision 4).

    Attributes:
        num_ctx: Size of the context window.
        num_predict: Most tokens generated.
        temperature: 0 for one query, 0.7 for the N draws of CP-04.
        seed: 0 for one query, 1..N for the draws.
    """

    num_ctx: int = NUM_CTX
    num_predict: int = NUM_PREDICT_SQL
    temperature: float = 0.0
    seed: int = 0

    def as_dict(self) -> dict:
        """The options as Ollama's ``options`` object."""
        return {
            "num_ctx": self.num_ctx,
            "num_predict": self.num_predict,
            "temperature": self.temperature,
            "seed": self.seed,
        }


@dataclass(frozen=True)
class ToolCall:
    """A function call the model asked for: its name and its arguments (decision 14)."""

    name: str
    arguments: dict


@dataclass(frozen=True)
class Reply:
    """What ``chat`` returns from one ``/api/chat`` answer.

    Durations are seconds, converted from the nanoseconds Ollama gives.

    Attributes:
        text: The assistant message, empty when the model only called tools.
        tool_calls: The function calls the model asked for (decision 14).
        prompt_tokens: ``prompt_eval_count``: tokens read from the prompt.
        eval_tokens: ``eval_count``: tokens generated.
        total_duration: Whole call, loading included.
        load_duration: Time to load the model (decision 4: noted apart).
        prompt_eval_duration: Time to read the prompt.
        eval_duration: Time to generate the answer.
        model: The model that answered.
        done_reason: Why the generation stopped (``stop``, ``length``…).
    """

    text: str
    tool_calls: tuple[ToolCall, ...]
    prompt_tokens: int
    eval_tokens: int
    total_duration: float
    load_duration: float
    prompt_eval_duration: float
    eval_duration: float
    model: str
    done_reason: str | None

    @property
    def read_tokens_per_second(self) -> float | None:
        """Prompt reading speed, or None when the duration is unknown."""
        return self.prompt_tokens / self.prompt_eval_duration if self.prompt_eval_duration else None

    @property
    def gen_tokens_per_second(self) -> float | None:
        """Generation speed, or None when the duration is unknown."""
        return self.eval_tokens / self.eval_duration if self.eval_duration else None


class Client:
    """A client of one Ollama server, reached over HTTP."""

    def __init__(self, host: str = DEFAULT_HOST, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.host = host.rstrip("/")
        self.timeout = timeout

    def chat(
        self,
        model: str,
        messages: list[dict],
        *,
        options: Options,
        tools: list[dict] | None = None,
    ) -> Reply:
        """Send ``messages`` to ``model`` and return its reply.

        Raises:
            PromptTooLong: if the estimated prompt, tools included, plus ``num_predict`` exceeds ``num_ctx``,
                before any send.
            Truncated: if ``prompt_eval_count`` leaves no room for ``num_predict`` (silent truncation).
            LlmUnavailable, LlmTimeout, LlmHTTPError: for a transport failure, none carrying a secret.
        """
        estimate = estimate_tokens(messages, tools)
        if estimate + options.num_predict > options.num_ctx:
            raise PromptTooLong(
                f"invite d'environ {estimate} jetons plus {options.num_predict} de génération, "
                f"au-delà de num_ctx={options.num_ctx}"
            )
        payload: dict = {
            "model": model,
            "messages": list(messages),
            "stream": False,
            "options": options.as_dict(),
        }
        if tools is not None:
            payload["tools"] = tools
        reply = _parse_reply(self._post("/api/chat", payload))
        if reply.prompt_tokens + options.num_predict > options.num_ctx:
            raise Truncated(
                f"prompt_eval_count={reply.prompt_tokens} plus num_predict={options.num_predict} "
                f"dépasse num_ctx={options.num_ctx} : invite tronquée"
            )
        return reply

    def running(self) -> list[dict]:
        """The models loaded, from ``/api/ps``; each gives its ``size`` and ``size_vram`` (decision 1)."""
        return self._get("/api/ps").get("models", [])

    def installed(self) -> list[str]:
        """The names of the models that run on this server, with their tags, from ``/api/tags``.

        Ollama also lists there the models of its cloud, with the server that runs them (``remote_host``):
        they are not local, and are left out (SEC-06).
        """
        models = self._get("/api/tags").get("models") or []
        return [
            model["name"] for model in models if not (model.get("remote_host") or model.get("remote_model"))
        ]

    def capabilities(self, model: str) -> frozenset[str] | None:
        """What ``model`` can do, from ``/api/show``: ``completion`` to chat, ``tools`` to call functions…;
        None if Ollama does not tell."""
        told = self._post("/api/show", {"model": model}).get("capabilities")
        return None if told is None else frozenset(told)

    def version(self) -> str:
        """The server version, from ``/api/version``."""
        return self._get("/api/version").get("version", "")

    def _post(self, path: str, payload: dict) -> dict:
        request = Request(
            self.host + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self._send(request)

    def _get(self, path: str) -> dict:
        return self._send(Request(self.host + path, method="GET"))

    def _send(self, request: Request) -> dict:
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = response.read()
        except HTTPError as error:  # a status, which is also a response; its body may hold no useful text
            raise LlmHTTPError(f"Ollama a répondu {error.code}") from None
        except TimeoutError:
            raise LlmTimeout(f"Ollama n'a pas répondu en {self.timeout:g} s") from None
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise LlmTimeout(f"Ollama n'a pas répondu en {self.timeout:g} s") from None
            raise LlmUnavailable("Ollama est injoignable") from None
        except (
            HTTPException,
            OSError,
        ):  # cut or broken while the reply is read: RemoteDisconnected, a reset…
            raise LlmUnavailable("Ollama a coupé la connexion pendant sa réponse") from None
        return json.loads(body)


def estimate_tokens(messages: list[dict], tools: list[dict] | None = None) -> int:
    """The tokens of a prompt, estimated before the send: its messages and, rendered as JSON, its tools.

    Ollama writes the tools into the prompt, so they take room in ``num_ctx`` too (plan CP-05, lot 5,
    decision 6). The estimate is rough; ``prompt_eval_count`` at return is the exact guard (decision 4).
    """
    characters = sum(len(message.get("content", "")) for message in messages)
    if tools:
        characters += len(json.dumps(tools, ensure_ascii=False))
    return characters // CHARS_PER_TOKEN


def _parse_reply(data: dict) -> Reply:
    """Build a :class:`Reply` from one ``/api/chat`` answer."""
    message = data.get("message") or {}
    tool_calls = tuple(
        ToolCall(call["function"]["name"], dict(call["function"].get("arguments") or {}))
        for call in (message.get("tool_calls") or [])
    )
    return Reply(
        text=message.get("content", "") or "",
        tool_calls=tool_calls,
        prompt_tokens=int(data.get("prompt_eval_count") or 0),
        eval_tokens=int(data.get("eval_count") or 0),
        total_duration=_seconds(data.get("total_duration")),
        load_duration=_seconds(data.get("load_duration")),
        prompt_eval_duration=_seconds(data.get("prompt_eval_duration")),
        eval_duration=_seconds(data.get("eval_duration")),
        model=data.get("model", ""),
        done_reason=data.get("done_reason"),
    )


def _seconds(nanoseconds: object) -> float:
    """Nanoseconds, as Ollama reports durations, turned into seconds; a missing value is 0."""
    return (int(nanoseconds) if nanoseconds else 0) / 1_000_000_000


# --- API models (plan CP-02, lot 3, Marc 2026-11-16): Mistral and Groq ------
#
# The copilot can call an OpenAI-compatible ``/v1/chat/completions`` endpoint instead of local Ollama. Two
# providers are versioned in the code (decision of Marc): Mistral first, Groq on fallback. The addresses and
# the dated model identifiers were read from each account's ``/v1/models`` (see the lot-3 journal); never an
# alias "latest". The seed goes under the name each provider expects: Mistral ``random_seed``, Groq ``seed``.
# The key is read by ``config`` from ``.env`` and never printed; no error below carries it.

API_USER_AGENT = "mizan-text2sql/1.0"  # generic, no user or project detail (privacy)
# Completion budget (max_tokens) for the API. A reasoning model (Groq gpt-oss-120b) spends tokens on its
# chain of thought before the SQL, all counted against max_tokens, so the budget is wide enough that the SQL
# is not truncated (finish_reason "length" with an empty content); the local "SQL only" path keeps 384.
NUM_PREDICT_API = 4096
DEFAULT_RETRY_AFTER = 30.0  # seconds to wait on a 429 with no Retry-After header (bounded default)


@dataclass(frozen=True)
class Provider:
    """One API provider and its dated model (decision 9, amended by Marc 2026-11-16).

    Attributes:
        name: The provider label, kept in a trace.
        base_url: The ``/v1`` base of the OpenAI-compatible API.
        key_variable: The ``.env`` variable holding its key, read by ``config`` only.
        model: The dated model identifier (never a "latest" alias).
        seed_param: The field each provider expects for the seed (``random_seed`` or ``seed``).
    """

    name: str
    base_url: str
    key_variable: str
    model: str
    seed_param: str


MISTRAL = Provider(
    "mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", "mistral-medium-2604", "random_seed"
)
GROQ = Provider("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b", "seed")
PROVIDERS = {MISTRAL.name: MISTRAL, GROQ.name: GROQ}


class ApiError(LlmError):
    """Any failure of a call to an API model."""


class LocalModeRefused(ApiError):
    """Local mode (default): no API send is allowed, even to a loopback address (decision 9, SEC-06)."""


class RateLimited(ApiError):
    """A 429: the free offer's limit is reached; wait ``retry_after`` seconds, apart from the latencies."""

    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after
        super().__init__(f"limite atteinte (429) : attendre {retry_after:g} s")


class ServerError(ApiError):
    """A 5xx answer from the provider."""


class WrongCouple(ApiError):
    """A reply served by another provider or model than the one asked: a campaign stops (decision 9)."""


def classify_parts(messages: list[dict]) -> list[tuple[str, int]]:
    """The nature and the size (characters) of each message of a send, for the SEC-06 journal (decision 9).

    The natures are the schema and rules (and examples), the question, and, on a correction, the faulty query
    and the error message, none of them a result row. Two messages of the user in a row are those of an answer
    in natural language (``service/narration.py``): the second one holds the rows or the facts it is written from.
    """
    parts: list[tuple[str, int]] = []
    for index, message in enumerate(messages):
        role = message.get("role", "")
        content = message.get("content", "") or ""
        if role == "system":
            nature = "schéma des vues, règles et exemples"
        elif role == "assistant":
            nature = "requête proposée (correction)"
        elif role == "user":
            previous = messages[index - 1].get("role") if index > 0 else None
            nature = {
                "assistant": "message d'erreur (correction)",
                "user": "résultat ou faits (réponse rédigée)",
            }.get(previous, "question")
        else:
            nature = role or "inconnu"
        parts.append((nature, len(content)))
    return parts


class Journal:
    """The SEC-06 journal: the nature and size of each part of an API send, never the key nor what a part holds.

    ``entries`` keeps the records in memory; with a ``path``, each is also appended as one JSONL line.
    """

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else None
        self.entries: list[dict] = []

    def record(self, *, provider: str, model: str, seed: int, messages: list[dict]) -> None:
        """Append one send to the journal, by nature and size; never a key, never a line of result."""
        parts = classify_parts(messages)
        entry = {
            "horodatage": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
            "fournisseur": provider,
            "modele": model,
            "graine": seed,
            "parties": [{"nature": nature, "caracteres": size} for nature, size in parts],
            "caracteres_total": sum(size for _, size in parts),
        }
        self.entries.append(entry)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _api_reply(body: dict, *, served_model: str, elapsed: float) -> Reply:
    """Build a :class:`Reply` from one OpenAI-compatible chat completion."""
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    usage = body.get("usage") or {}
    return Reply(
        text=message.get("content") or "",
        tool_calls=(),
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        eval_tokens=int(usage.get("completion_tokens") or 0),
        total_duration=elapsed,
        load_duration=0.0,
        prompt_eval_duration=0.0,
        eval_duration=0.0,
        model=served_model,
        done_reason=choice.get("finish_reason"),
    )


class ApiClient:
    """A single-provider client of an OpenAI-compatible API, like :class:`Client` for the pipeline.

    Local mode (the default) refuses every send: the API is reached only when ``mode`` is ``"api"``, asked
    explicitly (decision 9). Each reply is checked to come from the requested couple (``X-Routed-Via`` or, for
    a direct provider, the ``model`` field); another couple raises :class:`WrongCouple` and stops a campaign.
    The keys are read by ``config`` and never printed: the provider's variable and its numbered variants
    (``GROQ_API_KEY``, ``GROQ_API_KEY_1`` …). On a 429, the refused key is set aside for the indicated delay
    and the next free key is tried at once, the same provider and model (décision de Marc, 20 novembre 2026).
    A call tries each key once at most, a ``Retry-After`` of 0 included (suite S3 of QR2). Only when every key
    waits, or was tried, does :class:`RateLimited` rise, with the shortest delay left; the client then starts
    again from that key. After an answer, the next call starts from the key that answered.
    """

    def __init__(
        self,
        provider: Provider,
        *,
        mode: str = "local",
        key: str | None = None,
        keys: Sequence[str] | None = None,
        journal: Journal | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        default_retry_after: float = DEFAULT_RETRY_AFTER,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider = provider
        self.mode = mode
        self._keys = tuple(keys) if keys else ((key,) if key else ())
        self.journal = journal
        self.timeout = timeout
        self.default_retry_after = default_retry_after
        self._clock = clock
        self._free_at: dict[str, float] = {}  # key → when its 429 delay ends; in memory only
        self._current = 0  # the index of the key tried first: the last that answered, or the soonest free

    def chat(
        self, model: str, messages: list[dict], *, options: Options, tools: list[dict] | None = None
    ) -> Reply:
        """Send ``messages`` to the provider's model and return its reply (decision 9).

        Raises:
            LocalModeRefused: in local mode, before any send.
            RateLimited: when every key has met a 429, with the shortest delay left, apart from the latencies.
            WrongCouple: if the reply names another provider or model.
            ServerError, LlmHTTPError, LlmTimeout, LlmUnavailable: for other failures, none carrying the key.
        """
        if self.mode != "api":
            raise LocalModeRefused("mode local : aucun envoi vers une API (décision 9)")
        keys = self._keys or tuple(config.api_keys(self.provider.key_variable))
        payload = {
            "model": model,
            "messages": list(messages),
            "temperature": options.temperature,
            "max_tokens": options.num_predict,
            self.provider.seed_param: options.seed,
        }
        now = None  # the instant of the last refusal, from which the delay left is counted
        tried: set[int] = set()  # each key at most once per call: a Retry-After of 0 moves to the next one
        for _ in keys:
            index = self._next_free(keys, tried)
            if index is None:
                break
            tried.add(index)
            key = keys[index]
            if self.journal is not None:
                self.journal.record(
                    provider=self.provider.name, model=model, seed=options.seed, messages=messages
                )
            start = time.perf_counter()
            status, body, headers = self._post(key, payload)
            elapsed = time.perf_counter() - start
            if status != 429:
                self._current = index
                return self._reply(status, body, headers, model, elapsed)
            now = self._clock()
            self._free_at[key] = now + self._retry_after(headers)  # set aside; try the next key
        if now is None:  # every key was already waiting: nothing was sent
            now = self._clock()
        soonest = min(range(len(keys)), key=lambda i: self._free_at.get(keys[i], now))
        self._current = soonest
        raise RateLimited(max(0.0, self._free_at.get(keys[soonest], now) - now))

    def _next_free(self, keys: Sequence[str], tried: Collection[int] = ()) -> int | None:
        """The first key from the current one, not yet ``tried``, whose 429 delay is over; else None."""
        now = self._clock()
        for step in range(len(keys)):
            index = (self._current + step) % len(keys)
            if index not in tried and self._free_at.get(keys[index], now) <= now:
                return index
        return None

    def _reply(self, status: int, body: dict, headers: dict, model: str, elapsed: float) -> Reply:
        """The reply of a send that met no 429, or the error of its status."""
        if status >= 500:
            raise ServerError(f"{self.provider.name} a répondu {status}")
        if status != 200:
            raise LlmHTTPError(f"{self.provider.name} a répondu {status}")
        served = headers.get("X-Routed-Via") or headers.get("x-routed-via") or body.get("model", "")
        self._check_couple(served, model)
        return _api_reply(body, served_model=body.get("model") or model, elapsed=elapsed)

    def _check_couple(self, served: str, requested_model: str) -> None:
        expected_routed = f"{self.provider.name}/{requested_model}"
        if served not in (requested_model, expected_routed):
            raise WrongCouple(
                f"réponse servie par {served!r}, couple demandé {expected_routed!r} : la campagne s'arrête"
            )

    def _retry_after(self, headers: dict) -> float:
        value = headers.get("Retry-After") or headers.get("retry-after")
        if value:
            try:
                return float(value)
            except ValueError:
                pass  # an HTTP-date form: fall back to the bounded default
        return self.default_retry_after

    def _post(self, key: str, payload: dict) -> tuple[int, dict, dict]:
        request = Request(
            self.provider.base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {key}",  # the key stays in the header, never in a log or an error
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": API_USER_AGENT,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return response.status, json.loads(response.read() or b"{}"), dict(response.headers)
        except HTTPError as error:  # a status with a body; neither carries the key
            try:
                body = json.loads(error.read() or b"{}")
            except (ValueError, HTTPException, OSError):
                body = {}
            return error.code, body, dict(error.headers)
        except TimeoutError:
            raise LlmTimeout(f"{self.provider.name} n'a pas répondu en {self.timeout:g} s") from None
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise LlmTimeout(f"{self.provider.name} n'a pas répondu en {self.timeout:g} s") from None
            raise LlmUnavailable(f"{self.provider.name} est injoignable") from None
        except (
            HTTPException,
            OSError,
        ):  # cut or broken while the reply is read: RemoteDisconnected, a reset…
            raise LlmUnavailable(f"{self.provider.name} a coupé la connexion pendant sa réponse") from None


class ServiceClient:
    """Service mode (api): Mistral first, Groq on fallback (decision 9, amended). Never in a campaign.

    On a provider's failure (a 429, a 5xx, a timeout or an unreachable server), the client falls back to the
    next; ``last_provider`` and ``last_model`` keep which couple served (decision 9). A wrong couple, which
    must stop a campaign, is not caught here and rises.
    """

    FALLBACK_ON = (RateLimited, ServerError, LlmTimeout, LlmUnavailable)

    def __init__(self, clients: list[ApiClient]) -> None:
        self.clients = list(clients)
        self.last_provider: str | None = None
        self.last_model: str | None = None

    def chat(
        self, model: str, messages: list[dict], *, options: Options, tools: list[dict] | None = None
    ) -> Reply:
        """Try each provider in order, falling back on a failure; return the first reply (decision 9)."""
        failures = []
        for client in self.clients:
            try:
                reply = client.chat(client.provider.model, messages, options=options, tools=tools)
            except self.FALLBACK_ON as error:
                failures.append(f"{client.provider.name} : {error}")
                continue
            self.last_provider = client.provider.name
            self.last_model = reply.model
            return reply
        raise ApiError("aucun fournisseur n'a répondu : " + " ; ".join(failures))
