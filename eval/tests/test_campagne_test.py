"""Chain of the local evaluations of the test, ``eval/scripts/campagne_test.py`` (QR2, lot 2, decision 10).

Without a base, a model nor a graphics card: the evaluator, the station and the kernel of Windows are fakes.
The script runs the evaluations asked in the order of lot 3, resumes the one that was cut, keeps Windows
awake, demands 6 GB of free memory before each system, once its model is loaded, takes a reading of the
station before each system and every 10 questions, and stops after the current question on a new process on
the card or under 2 GB.
"""

import importlib.util
import io
import json
from http.client import BadStatusLine, HTTPException, LineTooLong, RemoteDisconnected
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest
from mizan_text2sql import llm

EVAL = Path(__file__).resolve().parents[1]
SCRIPT = EVAL / "scripts" / "campagne_test.py"


def load_script():
    spec = importlib.util.spec_from_file_location("campagne_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script(monkeypatch, tmp_path):
    module = load_script()
    monkeypatch.setattr(module.jeu, "JOURNALS", tmp_path)
    return module


VSCODE = [12516, "Code.exe"]


class Station:
    """A station whose free memory and processes on the card follow the calls, reading after reading."""

    def __init__(self, memory=(16.0,), processes=((VSCODE,),)):
        self.memories, self.processes = list(memory), [list(p) for p in processes]
        self.readings = 0

    def memory_gb(self):
        value = self.memories[min(self.readings, len(self.memories) - 1)]
        return value

    def gpu(self):
        processes = self.processes[min(self.readings, len(self.processes) - 1)]
        self.readings += 1
        return {"utilisee_mio": 2400, "totale_mio": 4096, "processus": [list(p) for p in processes]}

    def power(self):
        return {"secteur": True, "batterie": 97}

    def ollama(self):
        return [{"modele": "qwen2.5-coder:7b-instruct-q4_K_M", "taille": 5100, "taille_vram": 2300}]


class Kernel:
    def __init__(self):
        self.states = []

    def SetThreadExecutionState(self, flags):  # noqa: N802 - the name of the Windows function
        self.states.append(flags)
        return 0x80000000


class Evaluator:
    """``jeu.run_evaluator`` for the chain: asks ``n`` questions, calling the watch as the evaluator does."""

    def __init__(self, script, n=25):
        self.script, self.n, self.calls, self.readings = script, n, [], []

    def __call__(self, system, subset, output, *, resume, questions, watch):
        self.calls.append((system, subset, resume, questions))
        judged = []
        for index in range(self.n + 1):
            if index:
                judged.append(f"n1-{index:03}")
            reading = watch(list(judged))
            if reading is not None:
                self.readings.append((system, reading))
                if reading.get("arret"):
                    raise self.script.jeu.Stopped(reading["arret"])


def run(script, systems=(), *, station=None, evaluator=None, kernel=None, warmed=None, jeu="test"):
    station = station or Station()
    evaluator = evaluator or Evaluator(script)
    kernel = kernel or Kernel()
    code = script.run(
        list(systems),
        jeu,
        station=station,
        kernel32=kernel,
        evaluate=evaluator,
        warm=(warmed.append if warmed is not None else lambda system: None),
    )
    return code, evaluator, kernel


def write_journal(script, system, finished):
    path = script.jeu.journal_path(system, "test")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "entete", "systeme": system}, {"type": "question", "id": "n1-001"}]
    lines += [{"type": "fin"}] if finished else []
    path.write_bytes("".join(json.dumps(line) + "\n" for line in lines).encode())


def test_the_chain_is_the_order_of_lot_3(script):
    assert script.CHAIN == (
        "fonctions-qwen7b",
        "copilote-qwen7b",
        "copilote-qwen7b-sans-exemples",
        "copilote-qwen7b-brut",
        "pipeline-arctic",
    )


def test_the_evaluations_asked_run_in_the_order_of_lot_3_with_their_subset(script):
    code, evaluator, _ = run(script, ["pipeline-arctic", "copilote-qwen7b-brut", "fonctions-qwen7b"])
    assert code == 0
    assert [call[:2] for call in evaluator.calls] == [
        ("fonctions-qwen7b", "test"),
        ("copilote-qwen7b-brut", "test"),
        ("pipeline-arctic", "test"),
    ]
    assert {call[0]: call[3] for call in evaluator.calls} == {
        "fonctions-qwen7b": "toutes",
        "copilote-qwen7b-brut": "sql-brut",
        "pipeline-arctic": "toutes",
    }
    _, everything, _ = run(script)
    assert [call[0] for call in everything.calls] == list(script.CHAIN)
    with pytest.raises(SystemExit, match="regex"):
        run(script, ["regex"])  # out of the chain


def test_the_chain_skips_an_evaluation_finished_and_resumes_the_one_cut(script):
    write_journal(script, "fonctions-qwen7b", finished=True)
    write_journal(script, "copilote-qwen7b", finished=False)
    _, evaluator, _ = run(script)
    assert [(call[0], call[2]) for call in evaluator.calls] == [
        ("copilote-qwen7b", True),
        ("copilote-qwen7b-sans-exemples", False),
        ("copilote-qwen7b-brut", False),
        ("pipeline-arctic", False),
    ]


def test_a_reading_before_each_system_then_every_10_questions(script):
    warmed = []
    _, evaluator, _ = run(script, ["fonctions-qwen7b", "copilote-qwen7b"], warmed=warmed)
    assert warmed == ["fonctions-qwen7b", "copilote-qwen7b"]  # each model loaded before its first reading
    readings = [reading for _, reading in evaluator.readings]
    assert [reading["apres"] for reading in readings] == [0, 10, 20, 0, 10, 20]
    first = readings[0]
    assert first["memoire_libre_go"] == 16.0 and first["alimentation"] == {"secteur": True, "batterie": 97}
    assert first["gpu"] == {"utilisee_mio": 2400, "totale_mio": 4096, "processus": [VSCODE]}
    assert first["processus_admis"] == [VSCODE] and first["ollama"][0]["taille_vram"] == 2300
    assert first["date"].endswith("Z") and not any(reading.get("arret") for reading in readings)


def test_a_new_process_on_the_card_stops_the_chain_after_the_current_question(script):
    training = [30440, "python.exe"]
    station = Station(processes=[[VSCODE]] * 2 + [[VSCODE, training]])  # seen at the reading after 20
    code, evaluator, _ = run(script, station=station)
    assert code == 1
    assert [call[0] for call in evaluator.calls] == ["fonctions-qwen7b"]  # nothing after
    system, last = evaluator.readings[-1]
    assert last["apres"] == 20 and "30440" in last["arret"] and "python.exe" in last["arret"]
    assert last["questions_faussees"] == [f"n1-{index:03}" for index in range(11, 21)]


def test_free_memory_under_2_gb_stops_the_chain(script):
    station = Station(memory=[16.0, 1.5])  # the start and the reading before the system, then after 10
    code, evaluator, _ = run(script, station=station)
    assert code == 1
    _, last = evaluator.readings[-1]
    assert last["apres"] == 10 and "2 Go" in last["arret"]
    assert last["questions_faussees"] == [f"n1-{index:03}" for index in range(1, 11)]


def test_the_chain_needs_6_gb_free_to_start(script):
    evaluator = Evaluator(script)
    with pytest.raises(SystemExit, match="6 Go"):
        run(script, station=Station(memory=[5.5]), evaluator=evaluator)
    assert evaluator.calls == []


def test_an_outage_stops_the_whole_chain_with_a_clear_message(script):
    """Review before the PR of lot 2: the journal of the system stays unfinished, and the chain resumes it."""

    class Down(Evaluator):
        def __call__(self, system, subset, output, *, resume, questions, watch):
            self.calls.append((system, subset, resume, questions))
            raise script.jeu.Outage("n1-002 : panne (LlmUnavailable : Ollama est injoignable)")

    evaluator, kernel = Down(script), Kernel()
    with pytest.raises(SystemExit) as stopped:
        run(script, evaluator=evaluator, kernel=kernel)
    assert [call[0] for call in evaluator.calls] == ["fonctions-qwen7b"]  # nothing after
    message = str(stopped.value)
    assert "fonctions-qwen7b" in message and "Ollama est injoignable" in message
    assert "chaîne" in message and "reprend" in message
    assert kernel.states == [0x80000003, 0x80000000]  # Windows may sleep again


def test_windows_is_kept_awake_while_the_chain_runs_even_when_it_stops(script):
    _, _, kernel = run(script, ["fonctions-qwen7b"])
    assert kernel.states == [
        0x80000003,
        0x80000000,
    ]  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    _, _, stopped = run(script, station=Station(memory=[16.0, 1.0]))
    assert stopped.states == [0x80000003, 0x80000000]


def test_the_readings_of_nvidia_smi_are_parsed(script):
    gpu = script.parse_gpu(
        "41, 4096\n",
        "12516, C:\\Users\\NANKOULI\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe, [N/A]\n"
        "4, System, 2200\n",
    )
    assert gpu == {
        "utilisee_mio": 41,
        "totale_mio": 4096,
        "processus": [[12516, "Code.exe"], [4, "System"]],
    }
    assert script.parse_gpu("41, 4096\n", "") == {"utilisee_mio": 41, "totale_mio": 4096, "processus": []}


def test_a_last_reading_follows_the_last_question_of_a_system(script):
    """Review of step 2.2: the questions after the last multiple of 10 are checked too."""
    watch = script.Watch(
        Station(processes=[[VSCODE]] * 3 + [[VSCODE, [30440, "python.exe"]]]), {"processus": None}
    )
    judged = [f"n1-{index:03}" for index in range(1, 26)]
    assert watch([]) is not None and watch(judged[:10]) is not None and watch(judged[:20]) is not None
    assert watch(judged[:25]) is None
    last = watch(judged[:25], last=True)
    assert last["apres"] == 25 and last["questions_faussees"] == judged[20:25] and "30440" in last["arret"]
    assert watch(judged[:20], last=True)["apres"] == 20  # a multiple of 10 that ends: one reading


@pytest.mark.parametrize(
    "error",
    [URLError(ConnectionRefusedError(10061, "refused")), ConnectionResetError(10054, "reset")],
    ids=["injoignable", "coupure"],
)
def test_ollama_out_of_reach_at_the_warm_up_stops_the_chain_with_the_message_of_an_outage(
    script, monkeypatch, error
):
    """Second review before the PR of lot 2: the message of an outage, never the trace of urllib."""
    local = SimpleNamespace(model="qwen2.5-coder:7b", client=llm.Client("http://127.0.0.1:11435"))
    monkeypatch.setattr(
        script.jeu, "build_system", lambda system, examples, subset: SimpleNamespace(step=local)
    )

    def urlopen(*args, **kwargs):
        raise error

    monkeypatch.setattr(script, "urlopen", urlopen)
    evaluator, kernel = Evaluator(script), Kernel()
    with pytest.raises(SystemExit) as stopped:
        script.run(["fonctions-qwen7b"], "test", station=Station(), kernel32=kernel, evaluate=evaluator)
    assert evaluator.calls == []  # nothing evaluated
    message = str(stopped.value)
    assert "fonctions-qwen7b" in message and "panne" in message and "chaîne" in message
    assert kernel.states == [0x80000003, 0x80000000]


# --- Suite S9 of QR2, plan HITL-02 and CP-06, lot 4 -------------------------------------------------------


def test_the_chain_needs_6_gb_free_before_each_system_not_only_at_the_start(script):
    """Review of lot 3 of QR2 (26 November): C-local started under 6 GB, checked at the start only."""
    # The start and the readings of B (before it, after 10 and 20 questions), then 5.9 GB before C-local.
    station = Station(memory=[16.0, 16.0, 16.0, 5.9])
    evaluator, kernel, warmed = Evaluator(script), Kernel(), []
    with pytest.raises(SystemExit) as stopped:
        run(
            script,
            ["fonctions-qwen7b", "copilote-qwen7b"],
            station=station,
            evaluator=evaluator,
            kernel=kernel,
            warmed=warmed,
        )
    assert [call[0] for call in evaluator.calls] == ["fonctions-qwen7b"]  # C-local is never evaluated
    assert warmed == ["fonctions-qwen7b", "copilote-qwen7b"]  # its model loaded: the memory is read after
    message = str(stopped.value)
    assert "copilote-qwen7b" in message and "5.90 Go" in message and "6 Go" in message
    assert kernel.states == [0x80000003, 0x80000000]  # Windows may sleep again


def test_the_6_gb_are_read_once_the_warm_up_has_loaded_the_model(script):
    """Code review of lot 4: read before the warm-up, the guard missed the model the warm-up loads.

    The departure reading of the review (5.7 GB for C-local) comes after the warm-up; so did the stop of
    Arctic at 4.7 GB on the development set.
    """
    station, evaluator, warmed = Station(memory=[9.0]), Evaluator(script), []

    def warm(system):  # Arctic loaded: 4.3 GB less
        warmed.append(system)
        station.memories = [4.7]

    with pytest.raises(SystemExit) as stopped:
        script.run(
            ["pipeline-arctic"], "test", station=station, kernel32=Kernel(), evaluate=evaluator, warm=warm
        )
    assert warmed == ["pipeline-arctic"] and evaluator.calls == []  # loaded, never evaluated
    message = str(stopped.value)
    assert "pipeline-arctic" in message and "4.70 Go" in message and "6 Go" in message


def test_the_guard_compares_the_free_memory_read_not_its_rounding(script):
    """Review of lot 3 of QR2: 1.96 GB, rounded to 2.0 for the journal, did not stop the chain."""
    code, evaluator, _ = run(script, station=Station(memory=[16.0, 1.96]))
    assert code == 1
    _, last = evaluator.readings[-1]
    assert last["apres"] == 10 and last["memoire_libre_go"] == 2.0  # the journal keeps its tenth
    assert "sous 2 Go (1.96 Go)" in last["arret"]
    assert last["questions_faussees"] == [f"n1-{index:03}" for index in range(1, 11)]


class Polling(Station):
    """A station whose reading of Ollama is that of ``campagne_test.Station``: ``/api/ps`` by ``urlopen``."""

    def __init__(self, script, **kwargs):
        super().__init__(**kwargs)
        self.script = script

    def ollama(self):
        return self.script.Station.ollama(self)


OLLAMA_DOWN = [
    URLError(ConnectionRefusedError(10061, "refused")),
    RemoteDisconnected("Remote end closed connection without response"),
    BadStatusLine("x"),
    TimeoutError("timed out"),
]
OLLAMA_DOWN_IDS = ["injoignable", "coupure", "réponse illisible", "muet"]


@pytest.mark.parametrize("error", OLLAMA_DOWN, ids=OLLAMA_DOWN_IDS)
def test_ollama_down_between_two_questions_gives_the_message_of_an_outage_at_the_reading(
    script, monkeypatch, error
):
    """Reviews of lot 2 of QR2: the readings of the station gave the trace of urllib, not an outage."""
    calls = []

    def urlopen(url, *args, **kwargs):
        calls.append(url)
        if len(calls) > 1:  # up at the reading before the system, down at the reading after 10 questions
            raise error
        return io.BytesIO(b'{"models": []}')

    monkeypatch.setattr(script, "urlopen", urlopen)
    evaluator, kernel = Evaluator(script), Kernel()
    with pytest.raises(SystemExit) as stopped:
        run(script, ["fonctions-qwen7b"], station=Polling(script), evaluator=evaluator, kernel=kernel)
    assert calls == [f"{script.llm.DEFAULT_HOST}/api/ps"] * 2
    message = str(stopped.value)
    assert "fonctions-qwen7b" in message and "panne" in message and "Ollama ne répond pas" in message
    assert "reprend" in message
    assert kernel.states == [0x80000003, 0x80000000]


def test_ollama_answering_what_is_not_json_at_a_reading_gives_the_message_of_an_outage(script, monkeypatch):
    """Code review of lot 4: a status 200 whose body is no JSON (a page of a proxy) gave the trace of json."""
    calls = []

    def urlopen(url, *args, **kwargs):
        calls.append(url)
        return io.BytesIO(b'{"models": []}' if len(calls) == 1 else b"<html>502 Bad Gateway</html>")

    monkeypatch.setattr(script, "urlopen", urlopen)
    with pytest.raises(SystemExit) as stopped:
        run(script, ["fonctions-qwen7b"], station=Polling(script))
    message = str(stopped.value)
    assert "fonctions-qwen7b" in message and "panne" in message and "Ollama ne répond pas" in message


@pytest.mark.parametrize("error", OLLAMA_DOWN, ids=OLLAMA_DOWN_IDS)
def test_ollama_down_when_the_evaluator_reads_the_models_gives_the_message_of_an_outage(
    script, monkeypatch, error
):
    """Reviews of lot 2 of QR2: ``model_ids`` of run_evaluator, out of ``score``, gave the trace of urllib."""
    local = SimpleNamespace(model="qwen2.5-coder:7b", client=llm.Client("http://127.0.0.1:11435"))

    def urlopen(*args, **kwargs):
        raise error

    monkeypatch.setattr(script.jeu, "urlopen", urlopen)  # that of jeu_text2sql.ollama_tags
    with pytest.raises(llm.LlmUnavailable, match="Ollama ne répond pas"):
        script.jeu.model_ids(SimpleNamespace(step=local))

    class Reading(Evaluator):
        """``run_evaluator`` up to its header: the digest of each model, before the first question."""

        def __call__(self, system, subset, output, *, resume, questions, watch):
            self.calls.append((system, subset, resume, questions))
            self.script.jeu.model_ids(SimpleNamespace(step=local))

    evaluator, kernel = Reading(script), Kernel()
    with pytest.raises(SystemExit) as stopped:
        run(script, evaluator=evaluator, kernel=kernel)
    assert [call[0] for call in evaluator.calls] == ["fonctions-qwen7b"]  # nothing after
    message = str(stopped.value)
    assert "fonctions-qwen7b" in message and "panne" in message and "Ollama ne répond pas" in message
    assert kernel.states == [0x80000003, 0x80000000]


@pytest.mark.parametrize(
    "error",
    [BadStatusLine("x"), LineTooLong("header line"), HTTPException("x")],
    ids=["BadStatusLine", "LineTooLong", "HTTPException"],
)
def test_any_http_exception_at_the_warm_up_stops_the_chain_with_the_message_of_an_outage(
    script, monkeypatch, error
):
    """Suite of the review of lot 1 (plan HITL-02): the warm-up caught IncompleteRead only."""
    local = SimpleNamespace(model="qwen2.5-coder:7b", client=llm.Client("http://127.0.0.1:11435"))
    monkeypatch.setattr(
        script.jeu, "build_system", lambda system, examples, subset: SimpleNamespace(step=local)
    )

    def urlopen(*args, **kwargs):
        raise error

    monkeypatch.setattr(script, "urlopen", urlopen)
    evaluator, kernel = Evaluator(script), Kernel()
    with pytest.raises(SystemExit) as stopped:
        script.run(["fonctions-qwen7b"], "test", station=Station(), kernel32=kernel, evaluate=evaluator)
    assert evaluator.calls == []  # nothing evaluated
    message = str(stopped.value)
    assert "fonctions-qwen7b" in message and "panne" in message and "préchauffage" in message
    assert kernel.states == [0x80000003, 0x80000000]
