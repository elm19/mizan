"""Ollama client of the copilot (``llm.py``), without a model: a fake HTTP server stands for Ollama (lot 1).

Plan CP-02, step 1.1 and decision 4. The client talks to ``/api/chat`` and ``/api/ps`` over the standard
library only (decision 10). Every test runs in the CI, with no container and no GPU.
"""

import json
import threading
from http.client import BadStatusLine, HTTPException, IncompleteRead, LineTooLong, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError

import pytest
from mizan_text2sql import llm

# A well-formed ``/api/chat`` answer of Ollama; durations are nanoseconds (decision 4).
CHAT = {
    "model": "qwen2.5-coder",
    "message": {"role": "assistant", "content": "```sql\nselect 1\n```"},
    "done": True,
    "done_reason": "stop",
    "total_duration": 2_000_000_000,
    "load_duration": 500_000_000,
    "prompt_eval_count": 10,
    "prompt_eval_duration": 1_000_000_000,
    "eval_count": 20,
    "eval_duration": 1_000_000_000,
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # noqa: D401 - silence the test server
        pass

    def _reply(self, body: dict) -> None:
        payload = json.dumps(self.server.responses.get(self.path, body)).encode("utf-8")
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - name imposed by BaseHTTPRequestHandler
        self.server.requests.append((self.path, "GET", None))
        self._reply({"models": []})

    def do_POST(self) -> None:  # noqa: N802 - name imposed by BaseHTTPRequestHandler
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.requests.append((self.path, "POST", body))
        self._reply(CHAT)


class FakeOllama:
    """A fake Ollama on ``127.0.0.1``: it records requests and returns canned JSON."""

    def __init__(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.requests = []
        self.server.responses = {}
        self.server.status = 200
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "FakeOllama":
        self.thread.start()
        return self

    def __exit__(self, *args) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    @property
    def requests(self) -> list:
        return self.server.requests


def test_chat_sends_the_options_and_reads_the_reply() -> None:
    """The request carries the model, the messages, ``stream: false`` and the options (decision 4)."""
    with FakeOllama() as fake:
        client = llm.Client(fake.url)
        reply = client.chat(
            "qwen2.5-coder",
            [{"role": "user", "content": "Combien ?"}],
            options=llm.Options(num_predict=384, temperature=0.0, seed=0),
        )
    path, method, body = fake.requests[-1]
    assert (path, method) == ("/api/chat", "POST")
    assert body["model"] == "qwen2.5-coder"
    assert body["messages"] == [{"role": "user", "content": "Combien ?"}]
    assert body["stream"] is False
    assert body["options"] == {"num_ctx": 4096, "num_predict": 384, "temperature": 0.0, "seed": 0}
    assert reply.text == "```sql\nselect 1\n```"
    assert (reply.prompt_tokens, reply.eval_tokens) == (10, 20)
    assert reply.total_duration == pytest.approx(2.0)
    assert reply.load_duration == pytest.approx(0.5)
    assert reply.read_tokens_per_second == pytest.approx(10.0)
    assert reply.gen_tokens_per_second == pytest.approx(20.0)


def test_an_http_error_is_named() -> None:
    """A non-200 answer becomes a named error, without any secret."""
    with FakeOllama() as fake:
        fake.server.status = 500
        client = llm.Client(fake.url)
        with pytest.raises(llm.LlmHTTPError) as error:
            client.chat("qwen2.5-coder", [{"role": "user", "content": "x"}], options=llm.Options())
    assert "500" in str(error.value)


def test_a_timeout_is_named(monkeypatch) -> None:
    """A read that times out becomes ``LlmTimeout``."""

    def timeout(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(llm, "urlopen", timeout)
    client = llm.Client("http://127.0.0.1:11435")
    with pytest.raises(llm.LlmTimeout):
        client.chat("qwen2.5-coder", [{"role": "user", "content": "x"}], options=llm.Options())


def test_a_refused_connection_is_named(monkeypatch) -> None:
    """A connection that fails becomes ``LlmUnavailable``, not a bare URLError."""

    def refused(*args, **kwargs):
        raise URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(llm, "urlopen", refused)
    client = llm.Client("http://127.0.0.1:11435")
    with pytest.raises(llm.LlmUnavailable):
        client.chat("qwen2.5-coder", [{"role": "user", "content": "x"}], options=llm.Options())


def test_a_prompt_too_long_is_refused_before_the_send() -> None:
    """An oversize prompt is refused before any request leaves (decision 4, silent truncation)."""
    with FakeOllama() as fake:
        client = llm.Client(fake.url)
        huge = [{"role": "user", "content": "x" * 100_000}]
        with pytest.raises(llm.PromptTooLong):
            client.chat("qwen2.5-coder", huge, options=llm.Options(num_ctx=4096, num_predict=384))
        assert fake.requests == []


def test_the_tools_count_in_the_estimate_of_the_prompt() -> None:
    """Plan CP-05, lot 5, decision 6: the tools take room in the context, so ``chat`` counts them too."""
    tool = {"type": "function", "function": {"name": "f", "description": "x" * 4000, "parameters": {}}}
    messages = [{"role": "user", "content": "Combien ?"}]
    assert llm.estimate_tokens(messages) == len("Combien ?") // llm.CHARS_PER_TOKEN
    assert llm.estimate_tokens(messages, [tool, tool]) > 2000
    with FakeOllama() as fake:
        client = llm.Client(fake.url)
        client.chat("qwen2.5-coder", messages, options=llm.Options(num_predict=256), tools=[tool])
        with pytest.raises(llm.PromptTooLong):
            client.chat("qwen2.5-coder", messages, options=llm.Options(num_predict=256), tools=[tool] * 4)
        assert len(fake.requests) == 1  # refused before the send


def test_a_silent_truncation_is_caught_on_return() -> None:
    """``prompt_eval_count`` that leaves no room for ``num_predict`` is a truncation (decision 4)."""
    with FakeOllama() as fake:
        fake.server.responses["/api/chat"] = {**CHAT, "prompt_eval_count": 4000}
        client = llm.Client(fake.url)
        with pytest.raises(llm.Truncated):
            client.chat(
                "qwen2.5-coder",
                [{"role": "user", "content": "court"}],
                options=llm.Options(num_ctx=4096, num_predict=384),
            )


def test_tools_are_sent_and_tool_calls_are_read() -> None:
    """A request with ``tools`` carries them; the ``tool_calls`` of the reply are read (decision 14)."""
    tool_calls = [{"function": {"name": "livraisons", "arguments": {"reference": "E-COM11"}}}]
    with FakeOllama() as fake:
        fake.server.responses["/api/chat"] = {
            **CHAT,
            "message": {"role": "assistant", "content": "", "tool_calls": tool_calls},
        }
        client = llm.Client(fake.url)
        schema = {"type": "function", "function": {"name": "livraisons", "parameters": {}}}
        reply = client.chat(
            "qwen2.5-coder",
            [{"role": "user", "content": "x"}],
            options=llm.Options(),
            tools=[schema],
        )
    assert fake.requests[-1][2]["tools"] == [schema]
    assert reply.tool_calls == (llm.ToolCall("livraisons", {"reference": "E-COM11"}),)


def test_running_reads_the_vram_share() -> None:
    """``running`` reads ``/api/ps``, with the ``size_vram`` of each model (decision 1)."""
    models = [{"name": "qwen2.5-coder", "size": 5_000_000_000, "size_vram": 3_000_000_000}]
    with FakeOllama() as fake:
        fake.server.responses["/api/ps"] = {"models": models}
        client = llm.Client(fake.url)
        running = client.running()
    assert running == models
    assert running[0]["size_vram"] == 3_000_000_000


# --- API models of lot 3 (Marc, 2026-11-16): Mistral and Groq ---------------

# A well-formed OpenAI-compatible chat completion; the model echoes the one asked (decision 9).
COMPLETION = {
    "id": "cmpl-1",
    "object": "chat.completion",
    "model": "mistral-medium-2604",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "```sql\nselect 1\n```"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
}
SECRET_KEY = "sk-secret-ne-doit-jamais-fuiter-0001"


class _OpenAiHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # noqa: D401 - silence the test server
        pass

    def do_POST(self) -> None:  # noqa: N802 - name imposed by BaseHTTPRequestHandler
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.requests.append((self.path, dict(self.headers), body))
        refused = self.server.refused.get(self.headers.get("Authorization", "").removeprefix("Bearer "))
        if refused is not None:  # a 429 for this key alone, with its Retry-After
            payload = json.dumps({"message": "Rate limit exceeded"}).encode("utf-8")
            self.send_response(429)
            self.send_header("Retry-After", refused)
        else:
            payload = json.dumps(self.server.responses.get(self.path, COMPLETION)).encode("utf-8")
            self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        for name, value in self.server.extra_headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)


class FakeOpenAi:
    """A fake OpenAI-compatible endpoint on ``127.0.0.1``: canned JSON, a settable status and headers."""

    def __init__(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _OpenAiHandler)
        self.server.requests = []
        self.server.responses = {}
        self.server.status = 200
        self.server.extra_headers = {}
        self.server.refused = {}  # key → Retry-After of its 429
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "FakeOpenAi":
        self.thread.start()
        return self

    def __exit__(self, *args) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    @property
    def requests(self) -> list:
        return self.server.requests


def _provider(url, *, name="mistral", model="mistral-medium-2604", seed_param="random_seed") -> llm.Provider:
    return llm.Provider(
        name=name, base_url=url, key_variable="UNUSED_IN_TESTS", model=model, seed_param=seed_param
    )


def test_api_client_refuses_every_send_in_local_mode() -> None:
    """Mode local : le client par API refuse tout envoi, même vers une boucle locale (décision 9, SEC-06)."""
    with FakeOpenAi() as fake:  # a loopback address, like freellmapi
        client = llm.ApiClient(_provider(fake.url), mode="local", key=SECRET_KEY)
        with pytest.raises(llm.LocalModeRefused):
            client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())
        assert fake.requests == []  # rien n'est parti


def test_api_mode_must_be_asked_explicitly() -> None:
    """Le mode par défaut est local : il faut demander ``api`` explicitement (décision 9)."""
    client = llm.ApiClient(_provider("http://127.0.0.1:1"), key=SECRET_KEY)
    assert client.mode == "local"
    with pytest.raises(llm.LocalModeRefused):
        client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())


def test_seed_is_sent_under_the_name_each_provider_expects() -> None:
    """Mistral attend ``random_seed``, Groq ``seed`` ; la température et max_tokens suivent les options."""
    with FakeOpenAi() as fake:
        mistral = llm.ApiClient(_provider(fake.url, seed_param="random_seed"), mode="api", key=SECRET_KEY)
        mistral.chat(
            "mistral-medium-2604",
            [{"role": "user", "content": "q"}],
            options=llm.Options(num_predict=256, temperature=0.7, seed=3),
        )
        body = fake.requests[-1][2]
        assert body["model"] == "mistral-medium-2604"
        assert body["random_seed"] == 3 and "seed" not in body
        assert body["temperature"] == pytest.approx(0.7)
        assert body["max_tokens"] == 256
    with FakeOpenAi() as fake:
        fake.server.responses["/chat/completions"] = {**COMPLETION, "model": "openai/gpt-oss-120b"}
        groq = llm.ApiClient(
            _provider(fake.url, name="groq", model="openai/gpt-oss-120b", seed_param="seed"),
            mode="api",
            key=SECRET_KEY,
        )
        groq.chat("openai/gpt-oss-120b", [{"role": "user", "content": "q"}], options=llm.Options(seed=2))
        body = fake.requests[-1][2]
        assert body["seed"] == 2 and "random_seed" not in body


def test_a_reply_served_by_another_couple_stops_the_campaign() -> None:
    """Un ``model`` (ou ``X-Routed-Via``) qui nomme un autre couple arrête la campagne (décision 9)."""
    with FakeOpenAi() as fake:
        fake.server.responses["/chat/completions"] = {**COMPLETION, "model": "autre-modele"}
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY)
        with pytest.raises(llm.WrongCouple):
            client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())


def test_x_routed_via_is_checked_when_present() -> None:
    """L'en-tête ``X-Routed-Via`` prime sur le champ ``model`` : un autre routage arrête la campagne."""
    with FakeOpenAi() as fake:
        fake.server.extra_headers = {"X-Routed-Via": "autre/mistral-medium-2604"}
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY)
        with pytest.raises(llm.WrongCouple):
            client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())


def test_the_requested_couple_is_accepted() -> None:
    """Une réponse dont le champ ``model`` est celui demandé passe, et donne texte et jetons."""
    with FakeOpenAi() as fake:
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY)
        reply = client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())
    assert reply.text == "```sql\nselect 1\n```"
    assert (reply.prompt_tokens, reply.eval_tokens) == (12, 7)
    assert reply.model == "mistral-medium-2604"


def test_a_429_raises_rate_limited_with_the_indicated_delay() -> None:
    """Un 429 avec ``Retry-After`` fait attendre le délai indiqué (décision 9, hors latences)."""
    with FakeOpenAi() as fake:
        fake.server.status = 429
        fake.server.extra_headers = {"Retry-After": "7"}
        fake.server.responses["/chat/completions"] = {"message": "Rate limit exceeded"}
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY)
        with pytest.raises(llm.RateLimited) as error:
            client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())
    assert error.value.retry_after == pytest.approx(7.0)


def test_a_429_without_a_header_uses_the_bounded_default_delay() -> None:
    """Un 429 sans ``Retry-After`` fait attendre un délai par défaut borné (cas Mistral, découverte)."""
    with FakeOpenAi() as fake:
        fake.server.status = 429
        fake.server.responses["/chat/completions"] = {"message": "Rate limit exceeded"}
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY, default_retry_after=12.0)
        with pytest.raises(llm.RateLimited) as error:
            client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())
    assert error.value.retry_after == pytest.approx(12.0)


def test_an_http_error_never_carries_the_key() -> None:
    """Une erreur de transport ne porte jamais la clé (règle : aucune clé dans un message d'erreur)."""
    with FakeOpenAi() as fake:
        fake.server.status = 500
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY)
        with pytest.raises(llm.LlmError) as error:
            client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())
    assert SECRET_KEY not in str(error.value)


def test_the_sec06_journal_records_nature_and_size_without_the_key() -> None:
    """Chaque envoi est journalisé par nature et par taille ; la clé n'apparaît jamais (SEC-06)."""
    secret_row = "LIGNE-DE-RÉSULTAT-SECRÈTE"
    journal = llm.Journal()
    with FakeOpenAi() as fake:
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY, journal=journal)
        messages = [
            {"role": "system", "content": "Vues et règles."},
            {"role": "user", "content": "Combien ?"},
            {"role": "assistant", "content": "```sql\nselect boum\n```"},
            {"role": "user", "content": "Erreur : colonne inconnue"},
        ]
        client.chat("mistral-medium-2604", messages, options=llm.Options(seed=1))
    assert len(journal.entries) == 1
    entry = journal.entries[0]
    assert entry["fournisseur"] == "mistral" and entry["modele"] == "mistral-medium-2604"
    natures = [part["nature"] for part in entry["parties"]]
    assert len(natures) == 4  # une partie par message
    assert all("taille" in part or "caracteres" in part for part in entry["parties"])
    assert "résultat" not in " ".join(natures).lower()  # aucune nature « résultat »
    serialized = str(journal.entries)
    assert SECRET_KEY not in serialized and secret_row not in serialized  # ni clé ni ligne de résultat


def test_service_mode_falls_back_from_mistral_to_groq() -> None:
    """Repli en service seulement : Mistral échoue (429), le client passe à Groq (décision 9 amendée)."""
    with FakeOpenAi() as mistral_srv, FakeOpenAi() as groq_srv:
        mistral_srv.server.status = 429
        mistral_srv.server.responses["/chat/completions"] = {"message": "Rate limit exceeded"}
        groq_srv.server.responses["/chat/completions"] = {**COMPLETION, "model": "openai/gpt-oss-120b"}
        mistral = llm.ApiClient(_provider(mistral_srv.url), mode="api", key=SECRET_KEY)
        groq = llm.ApiClient(
            _provider(groq_srv.url, name="groq", model="openai/gpt-oss-120b", seed_param="seed"),
            mode="api",
            key=SECRET_KEY,
        )
        service = llm.ServiceClient([mistral, groq])
        reply = service.chat("ignoré", [{"role": "user", "content": "q"}], options=llm.Options())
    assert service.last_provider == "groq"
    assert reply.model == "openai/gpt-oss-120b"


# --- Corrections de la revue (lot 3) ----------------------------------------


@pytest.mark.parametrize("status", [400, 401, 403])
def test_a_4xx_error_never_carries_the_key(status) -> None:
    """Une erreur 400, 401 ou 403 est nommée et ne contient jamais la clé (mutant 3f)."""
    with FakeOpenAi() as fake:
        fake.server.status = status
        client = llm.ApiClient(_provider(fake.url), mode="api", key=SECRET_KEY)
        with pytest.raises(llm.LlmError) as error:
            client.chat("mistral-medium-2604", [{"role": "user", "content": "q"}], options=llm.Options())
    assert SECRET_KEY not in str(error.value)
    assert str(status) in str(error.value)


def test_service_does_not_fall_back_on_a_wrong_couple() -> None:
    """Un couple servi par un autre modèle arrête le service : l'erreur remonte, pas de repli (mutant 3g)."""
    with FakeOpenAi() as mistral_srv, FakeOpenAi() as groq_srv:
        mistral_srv.server.responses["/chat/completions"] = {**COMPLETION, "model": "autre-modele"}
        groq_srv.server.responses["/chat/completions"] = {**COMPLETION, "model": "openai/gpt-oss-120b"}
        mistral = llm.ApiClient(_provider(mistral_srv.url), mode="api", key=SECRET_KEY)
        groq = llm.ApiClient(
            _provider(groq_srv.url, name="groq", model="openai/gpt-oss-120b", seed_param="seed"),
            mode="api",
            key=SECRET_KEY,
        )
        service = llm.ServiceClient([mistral, groq])
        with pytest.raises(llm.WrongCouple):
            service.chat("x", [{"role": "user", "content": "q"}], options=llm.Options())
        assert groq_srv.requests == []  # Groq n'est jamais appelé : un couple faux n'est pas un repli


def test_service_falls_back_on_a_503() -> None:
    """Le service replie de Mistral vers Groq sur un 503 (mutant 3h)."""
    with FakeOpenAi() as mistral_srv, FakeOpenAi() as groq_srv:
        mistral_srv.server.status = 503
        mistral_srv.server.responses["/chat/completions"] = {"message": "service unavailable"}
        groq_srv.server.responses["/chat/completions"] = {**COMPLETION, "model": "openai/gpt-oss-120b"}
        mistral = llm.ApiClient(_provider(mistral_srv.url), mode="api", key=SECRET_KEY)
        groq = llm.ApiClient(
            _provider(groq_srv.url, name="groq", model="openai/gpt-oss-120b", seed_param="seed"),
            mode="api",
            key=SECRET_KEY,
        )
        service = llm.ServiceClient([mistral, groq])
        reply = service.chat("x", [{"role": "user", "content": "q"}], options=llm.Options())
    assert service.last_provider == "groq" and reply.model == "openai/gpt-oss-120b"


def test_the_sec06_journal_names_the_four_natures_of_a_correction() -> None:
    """Les natures exactes des quatre messages d'une correction sont journalisées (mutant 3i)."""
    messages = [
        {"role": "system", "content": "Vues, règles et exemples."},
        {"role": "user", "content": "Combien ?"},
        {"role": "assistant", "content": "```sql\nselect boum\n```"},
        {"role": "user", "content": "Erreur : colonne inconnue"},
    ]
    assert [nature for nature, _ in llm.classify_parts(messages)] == [
        "schéma des vues, règles et exemples",
        "question",
        "requête proposée (correction)",
        "message d'erreur (correction)",
    ]


# --- Several keys of one provider: on a 429, the next key at once (décision de Marc, 20 novembre 2026) ---

KEYS = ("sk-cle-une-ne-doit-jamais-fuiter", "sk-cle-deux-ne-doit-jamais-fuiter", "sk-cle-trois-ne-fuit-pas")
QUESTION = [{"role": "user", "content": "q"}]


def _key_of(request) -> str:
    return request[1].get("Authorization", "").removeprefix("Bearer ")


class _Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_429_on_one_key_retries_at_once_with_the_next_and_stays_on_it() -> None:
    """The refused key is set aside; the next answers, with no wait, and the following calls keep it."""
    with FakeOpenAi() as fake:
        fake.server.refused = {KEYS[0]: "600"}
        client = llm.ApiClient(_provider(fake.url), mode="api", keys=KEYS, clock=_Clock())
        reply = client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
        client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    assert reply.text == "```sql\nselect 1\n```"
    assert [_key_of(request) for request in fake.requests] == [KEYS[0], KEYS[1], KEYS[1]]


def test_when_every_key_is_refused_the_soonest_free_is_waited_for_and_tried_first() -> None:
    """Each key is tried once; ``RateLimited`` carries the shortest delay, and that key is tried next."""
    clock = _Clock()
    with FakeOpenAi() as fake:
        fake.server.refused = {KEYS[0]: "600", KEYS[1]: "45", KEYS[2]: "300"}
        client = llm.ApiClient(_provider(fake.url), mode="api", keys=KEYS, clock=clock)
        with pytest.raises(llm.RateLimited) as error:
            client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
        assert error.value.retry_after == pytest.approx(45.0)
        assert [_key_of(request) for request in fake.requests] == list(KEYS)
        fake.server.refused = {}
        clock.now += 45.0
        client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    assert _key_of(fake.requests[-1]) == KEYS[1]


def test_nothing_is_sent_while_every_key_waits() -> None:
    """A call while all keys wait sends nothing: it raises ``RateLimited`` with what is left to wait."""
    clock = _Clock()
    with FakeOpenAi() as fake:
        fake.server.refused = {KEYS[0]: "60", KEYS[1]: "90"}
        client = llm.ApiClient(_provider(fake.url), mode="api", keys=KEYS[:2], clock=clock)
        with pytest.raises(llm.RateLimited):
            client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
        clock.now += 20.0
        with pytest.raises(llm.RateLimited) as error:
            client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    assert len(fake.requests) == 2
    assert error.value.retry_after == pytest.approx(40.0)


def test_a_retry_after_of_0_moves_to_the_next_key() -> None:
    """Suite S3 of QR2: a key refused with ``Retry-After: 0`` is not tried again in the same call."""
    with FakeOpenAi() as fake:
        fake.server.refused = {KEYS[0]: "0"}
        client = llm.ApiClient(_provider(fake.url), mode="api", keys=KEYS, clock=_Clock())
        reply = client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    assert reply.text == "```sql\nselect 1\n```"
    assert [_key_of(request) for request in fake.requests] == [KEYS[0], KEYS[1]]


def test_every_key_refused_with_a_retry_after_of_0_is_tried_once() -> None:
    """Suite S3 of QR2: each key once, then ``RateLimited`` with nothing left to wait."""
    with FakeOpenAi() as fake:
        fake.server.refused = {key: "0" for key in KEYS}
        client = llm.ApiClient(_provider(fake.url), mode="api", keys=KEYS, clock=_Clock())
        with pytest.raises(llm.RateLimited) as error:
            client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    assert [_key_of(request) for request in fake.requests] == list(KEYS)
    assert error.value.retry_after == 0.0


def test_once_the_delay_of_the_first_key_is_over_the_key_that_answered_is_kept() -> None:
    """Suite S3 of QR2 (mutant M14): once the first key is free again, the key that answered is kept."""
    clock = _Clock()
    with FakeOpenAi() as fake:
        fake.server.refused = {KEYS[0]: "60"}
        client = llm.ApiClient(_provider(fake.url), mode="api", keys=KEYS, clock=clock)
        client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
        fake.server.refused = {}
        clock.now += 61.0
        client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    assert [_key_of(request) for request in fake.requests] == [KEYS[0], KEYS[1], KEYS[1]]


def test_the_keys_come_from_config_when_none_is_given(monkeypatch) -> None:
    """Without ``key`` nor ``keys``, the client reads every key of the provider's variable from ``config``."""
    asked = []

    def api_keys(variable: str) -> list[str]:
        asked.append(variable)
        return list(KEYS[:2])

    monkeypatch.setattr(llm.config, "api_keys", api_keys)
    with FakeOpenAi() as fake:
        fake.server.refused = {KEYS[0]: "60"}
        client = llm.ApiClient(_provider(fake.url), mode="api")
        client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    assert asked and set(asked) == {"UNUSED_IN_TESTS"}
    assert [_key_of(request) for request in fake.requests] == [KEYS[0], KEYS[1]]


def test_a_rotation_journals_each_send_and_no_error_carries_a_key() -> None:
    """Each send of a rotation is journalled (SEC-06); neither the journal nor the refusal names a key."""
    journal = llm.Journal()
    with FakeOpenAi() as fake:
        fake.server.refused = {key: "30" for key in KEYS}
        client = llm.ApiClient(_provider(fake.url), mode="api", keys=KEYS, journal=journal, clock=_Clock())
        with pytest.raises(llm.RateLimited) as error:
            client.chat("mistral-medium-2604", QUESTION, options=llm.Options())
    serialized = json.dumps(journal.entries, ensure_ascii=False)
    assert len(journal.entries) == len(KEYS)
    assert not any(key in serialized or key in str(error.value) for key in KEYS)


# Second review before the PR of lot 2 of QR2, point 3: a connection cut while the reply is read is an
# outage of the model (LlmUnavailable), which stops an evaluation and leaves its journal to be resumed; a
# delay stays LlmTimeout. Each exception, at the opening or at the reading, for each client.
CUTS = [
    pytest.param(
        "open", RemoteDisconnected("Remote end closed connection without response"), id="RemoteDisconnected"
    ),
    pytest.param("read", ConnectionResetError(10054, "connection reset"), id="ConnectionResetError"),
    pytest.param("read", IncompleteRead(b'{"model": "q', 120), id="IncompleteRead"),
    pytest.param("read", BrokenPipeError(32, "broken pipe"), id="BrokenPipeError"),
    pytest.param("read", OSError(10065, "network unreachable"), id="OSError"),
]


class _Cut:
    """A response of status 200 whose reading raises ``error``."""

    status = 200
    headers: dict = {}

    def __init__(self, error: BaseException) -> None:
        self.error = error

    def __enter__(self) -> "_Cut":
        return self

    def __exit__(self, *args) -> None:
        return None

    def read(self, *args) -> bytes:
        raise self.error


def _cut_at(monkeypatch, where: str, error: BaseException) -> None:
    def urlopen(*args, **kwargs):
        if where == "open":
            raise error
        return _Cut(error)

    monkeypatch.setattr(llm, "urlopen", urlopen)


CHATS = {
    "ollama": lambda: llm.Client("http://127.0.0.1:11435").chat(
        "qwen2.5-coder", QUESTION, options=llm.Options()
    ),
    "api": lambda: llm.ApiClient(_provider("http://127.0.0.1:1"), mode="api", key=SECRET_KEY).chat(
        "mistral-medium-2604", QUESTION, options=llm.Options()
    ),
}


@pytest.mark.parametrize("client", CHATS)
@pytest.mark.parametrize(("where", "error"), CUTS)
def test_a_connection_cut_while_the_reply_is_read_is_an_outage(monkeypatch, client, where, error) -> None:
    _cut_at(monkeypatch, where, error)
    with pytest.raises(llm.LlmUnavailable) as outage:
        CHATS[client]()
    assert SECRET_KEY not in str(outage.value)


# Suite S9 of QR2: any exception of http.client is an outage, not only IncompleteRead; BadStatusLine and
# LineTooLong are no OSError, and used to rise raw.
HTTP_EXCEPTIONS = [
    pytest.param("open", BadStatusLine("HTTP/1.1 9x9 ?"), id="BadStatusLine"),
    pytest.param("open", LineTooLong("header line"), id="LineTooLong"),
    pytest.param("read", LineTooLong("chunk size"), id="LineTooLong-read"),
    pytest.param("read", HTTPException("unknown"), id="HTTPException"),
]


@pytest.mark.parametrize("client", CHATS)
@pytest.mark.parametrize(("where", "error"), HTTP_EXCEPTIONS)
def test_any_exception_of_http_client_is_an_outage(monkeypatch, client, where, error) -> None:
    _cut_at(monkeypatch, where, error)
    with pytest.raises(llm.LlmUnavailable) as outage:
        CHATS[client]()
    assert SECRET_KEY not in str(outage.value)


@pytest.mark.parametrize("client", CHATS)
def test_a_delay_while_the_reply_is_read_stays_a_timeout(monkeypatch, client) -> None:
    _cut_at(monkeypatch, "read", TimeoutError("timed out"))
    with pytest.raises(llm.LlmTimeout):
        CHATS[client]()
