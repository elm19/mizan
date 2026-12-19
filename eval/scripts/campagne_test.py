"""Chain of the local evaluations of the test, in one go and by night (plan QR2, lot 2, decision 10).

The script runs the evaluations asked, in the order of lot 3 (§ 7 ter, decision 2), each by
``jeu_text2sql.run_evaluator``: an evaluation whose journal is finished is skipped, the one that was cut is
resumed (``--reprendre``), and C-brut and its witness run on the questions with a ``sql_brut``. It keeps
Windows awake while it runs (``SetThreadExecutionState``), and demands 6 GB of free memory before each system,
once its model is loaded (suite S9 of QR2, plan HITL-02 and CP-06, lot 4: at the start only, C-local had
started under 6 GB).

Before each system, its model is loaded into Ollama, so that the reading before the system sees the card as
the evaluation will use it: the process of WSL that carries Ollama (``System``, PID 4) appears on the card
only once a model is loaded (journal of lot 1). The processes of the first reading are those allowed; the
journal names them. Before each system, then every 10 questions, a reading of the free memory, of the
processes and the memory of the card (``nvidia-smi``), of the power and of ``ollama ps`` goes to the journal
of the system. The chain stops after the current question if a new process uses the card or if the free memory
falls under 2 GB, the memory read and not its tenth of the journal; the questions since the last reading are
marked: their durations are biased, their verdicts stand. Ollama out of reach, cut or mute out of ``score``
(at the warm-up, at a reading, or when the evaluator reads the digests of the models) is an outage, which
stops the whole chain with its message, never the trace of urllib.

Usage:
    uv run python eval/scripts/campagne_test.py [--systeme <système>]... [--jeu {test,dev}]
"""

import argparse
import ctypes
import importlib.util
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path, PureWindowsPath
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from mizan_text2sql import llm

SCRIPTS = Path(__file__).resolve().parent


def _load(name: str):
    """Load a sibling script that is not a package, as ``mesure_text2sql`` loads its siblings."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


jeu = _load("jeu_text2sql")


@contextmanager
def _ollama(when: str):
    """Turn Ollama out of reach, cut, mute or unreadable ``when`` it is called into ``llm.LlmUnavailable``.

    An outage, which stops the chain with its message (``_outage``), never the trace of urllib: any
    ``http.client.HTTPException`` (``BadStatusLine``, ``LineTooLong``…, suite of the review of lot 1 of plan
    HITL-02), any ``OSError``, a timeout included, and a body that is no JSON (code review of lot 4). An HTTP
    status is an answer of Ollama: it rises as it is.
    """
    try:
        yield
    except HTTPError:
        raise
    except (URLError, HTTPException, OSError, json.JSONDecodeError) as error:
        raise llm.LlmUnavailable(f"Ollama ne répond pas {when} : {error}") from None


_ollama_tags = jeu.ollama_tags


def ollama_tags(host: str) -> list[dict]:
    """``jeu.ollama_tags``, Ollama out of reach turned into an outage (suite S9 of QR2).

    ``run_evaluator`` reads by it the digest of each model (``model_ids``), out of ``score``, before the first
    question; jeu_text2sql.py is hashed by attendus.json and does not change: the chain gives it this one.
    """
    with _ollama("à la lecture de ses modèles"):
        return _ollama_tags(host)


jeu.ollama_tags = ollama_tags  # model_ids reads the name in its module at each call

# The local chain of lot 3, in its order: the candidates of the choice first, Arctic, the longest, last.
CHAIN = (
    "fonctions-qwen7b",
    "copilote-qwen7b",
    "copilote-qwen7b-sans-exemples",
    "copilote-qwen7b-brut",
    "pipeline-arctic",
)
START_GB = 6.0  # free memory demanded before each system
STOP_GB = 2.0  # the chain stops under it
EVERY = 10  # questions between two readings
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
NVIDIA_MEMORY = ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"]
NVIDIA_APPS = ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader"]


@dataclass(frozen=True)
class Step:
    """One evaluation of the chain: the system, its questions, and whether it resumes a cut journal."""

    system: str
    questions: str
    resume: bool


def plan(systems: Sequence[str], subset: str) -> list[Step]:
    """The evaluations to run, in the order of the chain; a journal finished is skipped, one cut resumed.

    Raises:
        SystemExit: for a system out of the chain.
    """
    unknown = sorted(set(systems) - set(CHAIN))
    if unknown:
        raise SystemExit(
            f"hors de la chaîne locale du lot 3 : {', '.join(unknown)} ; chaîne : {', '.join(CHAIN)}"
        )
    steps = []
    for system in (name for name in CHAIN if not systems or name in systems):
        state = jeu.journal_state(jeu.journal_path(system, subset))
        if state == "achevé":
            continue
        questions = "sql-brut" if system in jeu.RAW_ONLY and subset == "test" else "toutes"
        steps.append(Step(system, questions, state == "inachevé"))
    return steps


def parse_gpu(memory: str, apps: str) -> dict:
    """The memory of the card and its processes, from the two queries of ``nvidia-smi`` in CSV."""
    used, total = (int(value) for value in memory.strip().splitlines()[0].split(","))
    processes = []
    for line in apps.strip().splitlines():
        pid, name, *_ = (field.strip() for field in line.split(","))
        processes.append([int(pid), PureWindowsPath(name).name])
    return {"utilisee_mio": used, "totale_mio": total, "processus": processes}


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _PowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class Station:
    """The readings of this Windows station: memory, card, power, and the models Ollama holds."""

    def memory_gb(self) -> float:
        """Free physical memory, in GiB."""
        status = _MemoryStatus(dwLength=ctypes.sizeof(_MemoryStatus))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.ullAvailPhys / 2**30

    def gpu(self) -> dict:
        def query(command: list[str]) -> str:
            return subprocess.run(command, capture_output=True, text=True, timeout=60, check=True).stdout

        return parse_gpu(query(NVIDIA_MEMORY), query(NVIDIA_APPS))

    def power(self) -> dict:
        status = _PowerStatus()
        ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
        mains = {0: False, 1: True}.get(status.ACLineStatus)
        battery = None if status.BatteryLifePercent == 255 else status.BatteryLifePercent
        return {"secteur": mains, "batterie": battery}

    def ollama(self) -> list[dict]:
        """The models Ollama holds (``/api/ps``).

        Raises:
            llm.LlmUnavailable: if Ollama is out of reach, cuts the connection or does not answer.
        """
        with _ollama("au relevé du poste"), urlopen(f"{llm.DEFAULT_HOST}/api/ps", timeout=60) as response:
            models = json.loads(response.read()).get("models", [])
        return [
            {
                "modele": m.get("name"),
                "taille": m.get("size", 0) // 2**20,
                "taille_vram": m.get("size_vram", 0) // 2**20,
            }
            for m in models
        ]


def reading(station, free: float) -> dict:
    """A reading of the station, for the journal (decision 10); ``free``, its free memory, read once."""
    return {
        "date": jeu._now(),
        "memoire_libre_go": round(free, 1),
        "gpu": station.gpu(),
        "alimentation": station.power(),
        "ollama": station.ollama(),
    }


class Watch:
    """The watch ``run_evaluator`` calls: a reading before the system, every ``EVERY`` questions and after the
    last one.

    ``departure`` is shared by the whole chain: the processes of its first reading are those allowed.
    """

    def __init__(self, station, departure: dict, *, every: int = EVERY) -> None:
        self.station, self.departure, self.every = station, departure, every
        self.last = 0  # the questions judged at the last reading

    def __call__(self, judged: list[str], *, last: bool = False) -> dict | None:
        count = len(judged)
        if count and count % self.every and not last:
            return None
        free = self.station.memory_gb()
        found = reading(self.station, free) | {"apres": count}
        if self.departure.get("processus") is None:
            self.departure["processus"] = [list(process) for process in found["gpu"]["processus"]]
        if count == 0:
            found["processus_admis"] = self.departure["processus"]
        allowed = {pid for pid, _ in self.departure["processus"]}
        reasons = [
            f"nouveau processus sur la carte : {pid} {name}"
            for pid, name in found["gpu"]["processus"]
            if pid not in allowed
        ]
        if free < STOP_GB:  # the memory read: 1.96 GB, 2.0 in the journal, is under (suite S9 of QR2)
            reasons.append(f"mémoire libre sous 2 Go ({free:.2f} Go)")
        if reasons:
            found["arret"] = " ; ".join(reasons)
            found["questions_faussees"] = judged[self.last :]
        self.last = count
        return found


@contextmanager
def keep_awake(kernel32):
    """Keep Windows and its screen awake while the chain runs, then give the station back its sleep."""
    kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
    try:
        yield
    finally:
        kernel32.SetThreadExecutionState(ES_CONTINUOUS)


def warm_up(system: str) -> None:
    """Load the local models of ``system`` into Ollama, without a prompt: nothing is generated or measured.

    Raises:
        llm.LlmUnavailable: if Ollama is out of reach, cuts the connection, does not answer or answers what
            ``http.client`` cannot read: an outage, which stops the chain (second review before the PR of
            lot 2). An HTTP status rises as it is.
    """
    built = jeu.build_system(system, [], "test")
    clients = {
        (item.client.host, item.model)
        for item in jeu._components(built)
        if isinstance(getattr(item, "model", None), str) and type(getattr(item, "client", None)) is llm.Client
    }
    for host, model in sorted(clients):
        # The context of the evaluation (llm.Client sends it at each call): Ollama does not load it again.
        options = {"num_ctx": llm.NUM_CTX}
        payload = json.dumps({"model": model, "keep_alive": "2h", "options": options}).encode()
        request = Request(f"{host}/api/generate", data=payload, headers={"Content-Type": "application/json"})
        with _ollama(f"au préchauffage de {model}"), urlopen(request, timeout=600) as response:
            response.read()


def run(
    systems: Sequence[str],
    subset: str,
    *,
    station,
    kernel32,
    evaluate: Callable = jeu.run_evaluator,
    warm: Callable[[str], None] = warm_up,
) -> int:
    """Run the chain; 0 when it ends, 1 when the watch stopped it.

    Raises:
        SystemExit: for a system out of the chain; under 6 GB of free memory once the model of a system is
            loaded, before its evaluation, which is not started, those before it being done (suite S9 of QR2,
            code review of lot 4); at an outage of the infrastructure
            (``jeu.Outage``, or Ollama out of reach at the warm-up, at a reading or when the evaluator reads
            the models), which stops the whole chain: the journal of the system stays unfinished, and the
            next run of the chain resumes it.
    """
    steps = plan(systems, subset)
    departure: dict = {"processus": None}
    with keep_awake(kernel32):
        for index, step in enumerate(steps):
            try:
                warm(step.system)
            except llm.LlmUnavailable as down:
                raise _outage(step.system, down) from None
            free = station.memory_gb()
            if free < START_GB:  # its model loaded: the memory its evaluation starts with (review of lot 4)
                left = "rien n'est évalué" if index == 0 else "la chaîne s'arrête avant lui"
                raise SystemExit(
                    f"{step.system} : {free:.2f} Go de mémoire libre une fois son modèle chargé, sous les "
                    f"6 Go demandés avant chaque système : {left} ; relancer campagne_test.py une fois la "
                    "mémoire libérée"
                )
            output = jeu.journal_path(step.system, subset).with_suffix(".md")
            try:
                evaluate(
                    step.system,
                    subset,
                    output,
                    resume=step.resume,
                    questions=step.questions,
                    watch=Watch(station, departure),
                )
            except jeu.Stopped as stopped:
                print(f"{step.system} : arrêt après la question en cours ({stopped})", file=sys.stderr)
                return 1
            # LlmUnavailable rises out of score: Ollama down at a reading or when the models are read.
            except (jeu.Outage, llm.LlmUnavailable) as outage:
                raise _outage(step.system, outage) from None
    return 0


def _outage(system: str, outage: Exception) -> SystemExit:
    """The stop of the whole chain on an outage of the infrastructure, at ``system``."""
    return SystemExit(
        f"{system} : panne de l'infrastructure, toute la chaîne s'arrête ({outage}). "
        "Relancer campagne_test.py une fois la panne réparée : il reprend ce journal."
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--systeme", action="append", default=[], help="défaut : toute la chaîne")
    parser.add_argument("--jeu", choices=("test", "dev"), default="test")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(run(args.systeme, args.jeu, station=Station(), kernel32=ctypes.windll.kernel32))


if __name__ == "__main__":
    main()
