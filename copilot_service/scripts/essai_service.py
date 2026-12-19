"""End-to-end trial of the copilot service (plan HITL-02-CP-06, lot 2 step 2.3, lot 3 step 3.3).

The service runs apart, for instance on ``mizan20_hist``::

    $env:MIZAN_COPILOT_DB = "mizan20_hist"
    uv run uvicorn mizan_text2sql.service.app:app --port 8010

Then, from ``Mizan/``::

    uv run python copilot_service/scripts/essai_service.py --article 12 --fournisseur 7 \
        --questions n1-013,n2-026,sr-001

The script reads the token by ``config`` (environment, then ``.env``) and calls ``/health``, a route without
the token, ``/v1/context-questions``, each question pré-remplie of the context, then each development question
named by its identifier, under its own companies; with ``--signalement``, a report of the answer to the last
of them (lot 3), verdict ``erronee`` with its reference query as the correction. It prints statuses,
latencies, counts of rows and identifiers only: never the token, a row, a query nor the text of a question.
A question of the test set is refused: only ``dev.jsonl`` is read.
"""

import argparse
import json
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from mizan_text2sql import config, evaluation, systems

DEFAULT_URL = "http://127.0.0.1:8010"
TIMEOUT = 900.0  # seconds: five draws of a local model, maybe its loading first


def call(url: str, path: str, *, token: str | None = None, body: dict | None = None) -> tuple:
    """``(status, json body or None, seconds, headers)`` of one call; the token goes in its header only."""
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    request = Request(url.rstrip("/") + path, data=data, headers=headers, method="POST" if data else "GET")
    start = time.perf_counter()
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            status, raw, found = response.status, response.read(), dict(response.headers)
    except HTTPError as error:
        status, raw, found = error.code, error.read(), dict(error.headers)
    elapsed = time.perf_counter() - start
    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    return status, parsed, elapsed, found


def line(label: str, status: int, elapsed: float, body, headers: dict) -> str:
    """One line of the trial: its label, status and latencies; for an answer, counts and flags only."""
    text = f"{label} : statut {status}, {elapsed:.2f} s"
    if status == 200 and isinstance(body, dict):
        chart = body["chart"]["type"] if body.get("chart") else "aucun"
        text += (
            f" (service {body['latency_s']:.2f} s) ; moteur {body['engine']} ; abstention "
            f"{'oui' if body['abstained'] else 'non'} ; confiance {body['confidence']:.1f} ; "
            f"{len(body['rows'])} lignes ; tronqué {'oui' if body['truncated'] else 'non'} ; "
            f"graphique {chart}"
        )
    elif "Retry-After" in headers or "retry-after" in headers:
        text += f" ; Retry-After {headers.get('Retry-After') or headers.get('retry-after')} s"
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=DEFAULT_URL, help="adresse du service")
    parser.add_argument("--article", type=int, required=True, help="identifiant de l'article du contexte")
    parser.add_argument("--fournisseur", type=int, required=True, help="identifiant du fournisseur")
    parser.add_argument("--societes", default="1", help="sociétés des questions pré-remplies, ex. 1,3")
    parser.add_argument(
        "--questions", default="", help="identifiants de questions du développement, ex. n1-013"
    )
    parser.add_argument("--utilisateur", default="essai", help="identifiant de connexion transmis")
    parser.add_argument(
        "--signalement",
        action="store_true",
        help="signaler la réponse à la dernière question du développement",
    )
    args = parser.parse_args(argv)
    companies = [int(company) for company in args.societes.split(",")]
    wanted = [qid for qid in args.questions.split(",") if qid]
    dev = {question.id: question for question in evaluation.load_questions(systems.DEV)}
    unknown = [qid for qid in wanted if qid not in dev]
    if unknown:
        raise SystemExit(f"questions absentes du développement : {', '.join(unknown)}")
    token = config.api_key("MIZAN_COPILOT_TOKEN")

    status, body, elapsed, _ = call(args.url, "/health")
    print(f"/health : statut {status}, {elapsed:.2f} s", end="")
    if status == 200:
        print(
            f" ; {body['status']}, moteur {body['engine']}, modèle {body['model']}, mode {body['mode']}, "
            f"base {body['database']}, joignable {body['database_reachable']}, registre "
            f"{body.get('registry_reachable')}, code {body['code_commit']}"
        )
    else:
        print()
    status, _, elapsed, _ = call(args.url, "/v1/views")
    print(f"/v1/views sans jeton : statut {status}, {elapsed:.2f} s")
    status, views, elapsed, _ = call(args.url, "/v1/views", token=token)
    print(f"/v1/views : statut {status}, {elapsed:.2f} s ; {_count(status, views)} vues")
    path = f"/v1/context-questions?product_id={args.article}&supplier_id={args.fournisseur}"
    status, presets, elapsed, _ = call(args.url, path, token=token)
    print(f"/v1/context-questions : statut {status}, {elapsed:.2f} s ; {_count(status, presets)} questions")
    if status != 200 or not isinstance(presets, list):
        return 1  # a wrong token or a refused context: nothing to ask
    context = {"product_id": args.article, "supplier_id": args.fournisseur}
    answered = None  # (identifier, answer) of the last development question answered
    for preset in presets:
        body = {
            "preset_id": preset["preset_id"],
            "user_login": args.utilisateur,
            "company_ids": companies,
            "context": context,
        }
        print(line(preset["preset_id"], *_ask(args.url, token, body)))
    for qid in wanted:
        question = dev[qid]
        body = {
            "question": question.question,
            "user_login": args.utilisateur,
            "company_ids": list(question.companies),
        }
        label = f"{qid} (sociétés {','.join(map(str, question.companies))})"
        status, elapsed, found, headers = _ask(args.url, token, body)
        print(line(label, status, elapsed, found, headers), flush=True)
        if status == 200 and isinstance(found, dict):
            answered = (qid, found)
    if args.signalement:
        if answered is None:
            print("signalement : aucune réponse à signaler")
            return 1
        qid, found = answered
        report = {"answer_id": found["answer_id"], "user_login": args.utilisateur, "verdict": "erronee"}
        if dev[qid].sql is not None:
            report["corrected_sql"] = dev[qid].sql
        report["comment"] = f"essai du lot 3 : signalement de {qid}"
        status, created, elapsed, _ = call(args.url, "/v1/feedback", token=token, body=report)
        kept = (
            f" ; correction {created['correction_id']}, {created['review_status']}" if status == 201 else ""
        )
        print(f"signalement de {qid} : statut {status}, {elapsed:.2f} s{kept}")
    return 0


def _count(status: int, body) -> int | str:
    """The number of items of a list answered with 200, or « aucun » for any other answer."""
    return len(body) if status == 200 and isinstance(body, list) else "aucun"


def _ask(url: str, token: str, body: dict) -> tuple:
    status, found, elapsed, headers = call(url, "/v1/ask", token=token, body=body)
    return status, elapsed, found, headers


if __name__ == "__main__":
    sys.exit(main())
