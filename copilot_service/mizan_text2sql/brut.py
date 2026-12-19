"""C-brut of CP-09: the pipeline of C-local on Odoo's tables instead of the views (QR2, lot 2, decision 5).

The model sees the raw schema of ``eval/text2sql/schema-brut.json``: each table of the perimeter with its
columns granted, their PostgreSQL type, the table of their foreign key and their English label in Odoo, as
Odoo describes them, and nothing more (decision 4). The prompt gives the companies of the user and says that
the tables do not filter them: the model must filter on ``company_id`` itself, SEC-02 holding for the views
only. There is no example, since the development set has no ``sql_brut``.

The rest is that of C-local: the template « SQL only », 384 tokens, the query run in the sandbox (here the
raw one, ``sandbox.run_raw``) and, on a refusal or an error, the faulty query and the error given back to the
model, twice at most; never a line of result. ``confidence.Copilot`` draws it five times, as C-local. The
pipeline of C-local is not changed (decision 7): this class runs the same steps on its own prompt.
"""

import time
from collections.abc import Callable, Mapping, Sequence

from mizan_text2sql import llm, pipeline, prompts, sandbox


def render_schema(schema: Mapping[str, Sequence[Mapping]]) -> str:
    """The tables and their columns as a DDL, each column with its type, its key and its label in Odoo."""
    blocks = []
    for table, columns in schema.items():
        lines = [f"create table public.{table} ("]
        for index, column in enumerate(columns):
            definition = f"    {column['colonne']} {column['type']}"
            if column["cle"]:
                definition += f" references {column['cle']}"
            if index < len(columns) - 1:
                definition += ","
            if column["libelle"]:
                definition += f"  -- {column['libelle']}"
            lines.append(definition)
        lines.append(");")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _company_filter(companies: Sequence[int]) -> str:
    """The filter the model must write: ``company_id = 1``, or ``company_id in (1, 3)``."""
    if len(companies) == 1:
        return f"company_id = {companies[0]}"
    return f"company_id in ({', '.join(map(str, companies))})"


def _json_rule(schema: Mapping[str, Sequence[Mapping]]) -> list[str]:
    """What the raw sandbox refuses on the ``jsonb`` columns of ``schema``, or nothing if it has none.

    The function whitelist of ``sandbox.analyse_raw`` has no JSON operator: ``->``, ``->>`` and ``#>>`` are
    refused, a cast to text is not (correction 2 of the prompt, step 2.3).
    """
    columns = [f"{table}.{c['colonne']}" for table, cs in schema.items() for c in cs if c["type"] == "jsonb"]
    if not columns:
        return []
    reads = ", ".join(f"{name} se lit entière, ou en texte par un cast ({name}::text)" for name in columns)
    return [f"Les opérateurs et les fonctions JSON (->, ->>, #>>, jsonb_…) sont refusés : {reads}."]


def build_raw_messages(
    question: str, *, schema: Mapping[str, Sequence[Mapping]], companies: Sequence[int]
) -> list[dict]:
    """The chat messages of C-brut: the rules, the raw schema, then the question; no example, no result.

    The companies are filtered as Odoo does: a row is visible if its ``company_id`` is one of the user's or is
    null, a row without a company being shared (correction 1 of the prompt, step 2.3).
    """
    tables = ", ".join(schema)
    rules = [
        "Tu écris une requête SQL pour le dialecte PostgreSQL.",
        f"Tu ne lis que ces tables d'Odoo du schéma public : {tables}. "
        "Aucune autre table, aucune autre colonne que celles décrites, aucune écriture.",
        "Une seule instruction SELECT. Ces tables ne filtrent pas les sociétés : l'utilisateur ne voit que "
        f"ses sociétés. Filtre toi-même comme Odoo : garde une ligne si {_company_filter(companies)} ou si "
        "company_id est null, une ligne sans société étant partagée entre toutes les sociétés.",
        *_json_rule(schema),
        "Quand la question donne la référence d'un article (un code comme E-COM13 ou FURN_8888), "
        "filtre sur la colonne default_code de product_product, jamais sur le nom de l'article.",
        "Voici les tables, décrites par Odoo :",
        "",
        render_schema(schema),
        "",
        prompts.FINAL_INSTRUCTION[prompts.SQL_ONLY],
    ]
    return [
        {"role": "system", "content": "\n".join(rules)},
        {"role": "user", "content": question},
    ]


def raw_correction_messages(base: Sequence[dict], *, faulty_sql: str, error: str) -> list[dict]:
    """Append a correction turn to ``base``: the faulty query and the error, as C-local does on its views."""
    assistant = {"role": "assistant", "content": f"```sql\n{faulty_sql}\n```"}
    user = {
        "role": "user",
        "content": (
            "Cette requête a échoué à l'exécution.\n"
            f"Erreur : {error}\n"
            "Corrige la requête et renvoie uniquement la requête corrigée dans un bloc ```sql```. "
            "Garde le dialecte PostgreSQL et les mêmes tables."
        ),
    }
    return [*base, assistant, user]


class RawPipeline:
    """The pipeline of C-brut: generate on the raw schema, run in the raw sandbox, correct twice at most.

    Built from nothing by ``systemes_text2sql.py``; ``draw`` is what ``confidence.Copilot`` calls, ``answer``
    a greedy run. ``last_answer`` keeps the trace of the last question, as :class:`pipeline.Pipeline` does.

    Attributes:
        model: The Ollama model, that of C-local.
        schema: The tables of ``schema-brut.json``, ``{table: [column, …]}``.
        client: The client of the model.
        run: ``run(sql, companies)``, the raw sandbox on ``mizan20_hist``.
        correct, max_corrections, num_predict: The settings of C-local.
    """

    def __init__(
        self,
        model: str,
        schema: Mapping[str, Sequence[Mapping]],
        *,
        client,
        run: Callable[[str, Sequence[int]], sandbox.Result],
        correct: bool = True,
        max_corrections: int = pipeline.MAX_CORRECTIONS,
        num_predict: int = llm.NUM_PREDICT_SQL,
    ) -> None:
        self.model = model
        self.schema = dict(schema)
        self.client = client
        self.run = run
        self.correct = correct
        self.max_corrections = max_corrections
        self.num_predict = num_predict
        self.template = prompts.SQL_ONLY
        self.last_answer: pipeline.Answer | None = None

    def _run(
        self, question: str, companies: list[int], *, options: llm.Options
    ) -> tuple[pipeline.Answer, sandbox.Result | None]:
        """Generate, run and correct, as ``pipeline.Pipeline._run`` does on the views; a model error rises."""
        messages = build_raw_messages(question, schema=self.schema, companies=companies)
        trace = pipeline.Answer(question, (), ())
        self.last_answer = trace
        result: sandbox.Result | None = None
        start = time.perf_counter()
        try:
            for index in range(self.max_corrections + 1):
                reply = self.client.chat(self.model, messages, options=options)
                sql = prompts.extract_sql(reply.text)
                fields = {
                    "prompt_tokens": reply.prompt_tokens,
                    "eval_tokens": reply.eval_tokens,
                    "duration": reply.total_duration,
                }
                if sql is None:  # terminal: a retry would repeat it
                    trace.attempts.append(pipeline.Attempt(None, "pas de requête SQL lisible", **fields))
                    break
                try:
                    result = self.run(sql, companies)
                except sandbox.Refused as refusal:
                    result = None
                    trace.attempts.append(pipeline.Attempt(sql, str(refusal), **fields))
                    if not self.correct or index == self.max_corrections:
                        break
                    error = pipeline.correction_error(refusal, api=pipeline.sends_out(self.client))
                    messages = raw_correction_messages(messages, faulty_sql=sql, error=error)
                    continue
                trace.attempts.append(pipeline.Attempt(sql, None, **fields))
                trace.sql = sql
                break
        finally:
            trace.duration = time.perf_counter() - start
        return trace, result

    def answer(self, question: str, companies: list[int]) -> str | None:
        """Greedily (temperature 0, seed 0) give the SQL of the answer, or None after three failures."""
        options = llm.Options(num_predict=self.num_predict, temperature=0.0, seed=0)
        trace, _ = self._run(question, companies, options=options)
        return trace.sql

    def draw(
        self, question: str, companies: list[int], *, seed: int, temperature: float
    ) -> tuple[pipeline.Answer, sandbox.Result | None]:
        """One draw at a seed and a temperature, for the confidence of CP-04 (decision 8 of plan CP-02)."""
        options = llm.Options(num_predict=self.num_predict, temperature=temperature, seed=seed)
        return self._run(question, companies, options=options)
