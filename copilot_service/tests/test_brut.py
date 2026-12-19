"""C-brut of CP-09: the pipeline of C-local on the raw schema (plan QR2, lot 2, decisions 4 and 5).

Without a base and without a model: the prompt shows the tables and columns of the raw schema as Odoo
describes them, the company of the user and that the tables do not filter companies; never an example, never
a line of result. The pipeline generates, runs in the raw sandbox and corrects twice at most, as C-local.
"""

import pytest
from mizan_text2sql import brut, llm, pipeline, prompts, sandbox
from mizan_text2sql.sandbox import Refused, Result, Rule

SCHEMA = {
    "product_product": [
        {"colonne": "id", "type": "integer", "cle": None, "libelle": "ID"},
        {
            "colonne": "default_code",
            "type": "character varying",
            "cle": None,
            "libelle": "Internal Reference",
        },
        {
            "colonne": "product_tmpl_id",
            "type": "integer",
            "cle": "product_template",
            "libelle": "Product Template",
        },
    ],
    "stock_move": [
        {"colonne": "id", "type": "integer", "cle": None, "libelle": "ID"},
        {"colonne": "company_id", "type": "integer", "cle": "res_company", "libelle": "Company"},
        {"colonne": "product_qty", "type": "numeric", "cle": None, "libelle": None},
    ],
}
QUESTION = "Combien d'articles ont été livrés en octobre 2026 ?"


def reply(text: str, tokens: int = 100) -> llm.Reply:
    return llm.Reply(text, (), tokens, 10, 1.0, 0.0, 0.5, 0.5, "qwen", "stop")


class FakeClient:
    """Answers each call by the next text; keeps the messages and the options of each call."""

    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = []

    def chat(self, model, messages, *, options, tools=None):
        self.calls.append((model, [dict(m) for m in messages], options))
        return reply(self.texts.pop(0))


def test_the_schema_is_rendered_as_odoo_describes_it_and_nothing_more():
    text = brut.render_schema(SCHEMA)
    assert text == (
        "create table public.product_product (\n"
        "    id integer,  -- ID\n"
        "    default_code character varying,  -- Internal Reference\n"
        "    product_tmpl_id integer references product_template  -- Product Template\n"
        ");\n\n"
        "create table public.stock_move (\n"
        "    id integer,  -- ID\n"
        "    company_id integer references res_company,  -- Company\n"
        "    product_qty numeric\n"
        ");"
    )


def test_the_prompt_gives_the_raw_schema_and_the_company_and_no_example():
    system, user = brut.build_raw_messages(QUESTION, schema=SCHEMA, companies=[3])
    assert user == {"role": "user", "content": QUESTION}
    content = system["content"]
    assert system["role"] == "system" and brut.render_schema(SCHEMA) in content
    assert "product_product, stock_move" in content  # the tables, in the order of the schema
    assert "ne filtrent pas les sociétés" in content and "company_id = 3" in content
    assert "Exemple" not in content and "mizan_analytics" not in content and "v_" not in content
    assert content.endswith(prompts.FINAL_INSTRUCTION[prompts.SQL_ONLY])
    two = brut.build_raw_messages(QUESTION, schema=SCHEMA, companies=[1, 3])[0]["content"]
    assert "company_id in (1, 3)" in two


def test_the_companies_are_filtered_as_odoo_does_a_row_without_company_being_shared():
    """Correction 1 of the prompt (step 2.3): most articles and partners of Odoo have a null company_id."""
    content = brut.build_raw_messages(QUESTION, schema=SCHEMA, companies=[3])[0]["content"]
    assert "comme Odoo" in content and "company_id = 3 ou si company_id est null" in content
    assert "partagée entre toutes les sociétés" in content
    assert "dans chaque table qui a company_id" not in content
    two = brut.build_raw_messages(QUESTION, schema=SCHEMA, companies=[1, 3])[0]["content"]
    assert "company_id in (1, 3) ou si company_id est null" in two


def test_the_json_operators_the_raw_sandbox_refuses_are_named_for_each_jsonb_column():
    """Correction 2 of the prompt (step 2.3): the model is told what the raw sandbox refuses, not more."""
    named = {
        **SCHEMA,
        "product_template": [
            {"colonne": "id", "type": "integer", "cle": None, "libelle": "ID"},
            {"colonne": "name", "type": "jsonb", "cle": None, "libelle": "Name"},
        ],
    }
    content = brut.build_raw_messages(QUESTION, schema=named, companies=[1])[0]["content"]
    assert "Les opérateurs et les fonctions JSON (->, ->>, #>>, jsonb_…) sont refusés" in content
    assert (
        "product_template.name se lit entière, ou en texte par un cast (product_template.name::text)"
        in content
    )
    without = brut.build_raw_messages(QUESTION, schema=SCHEMA, companies=[1])[0]["content"]
    assert "JSON" not in without
    # The rule is that of the raw sandbox: the operators are refused, the cast to text is not.
    for query in (
        "select name ->> 'fr_FR' from product_template",
        "select name #>> '{fr_FR}' from product_template",
    ):
        with pytest.raises(Refused) as refusal:
            sandbox.analyse_raw(query, sandbox.PERIMETER)
        assert refusal.value.rule is Rule.FUNCTION
    sandbox.analyse_raw("select name::text from product_template", sandbox.PERIMETER)


def test_the_correction_shows_the_faulty_query_and_the_error_only():
    base = brut.build_raw_messages(QUESTION, schema=SCHEMA, companies=[1])
    messages = brut.raw_correction_messages(base, faulty_sql="select x from stock_move", error="colonne x")
    assert messages[:2] == base and len(messages) == 4
    assert messages[2] == {"role": "assistant", "content": "```sql\nselect x from stock_move\n```"}
    assert "colonne x" in messages[3]["content"] and "mêmes tables" in messages[3]["content"]


def test_the_raw_pipeline_corrects_twice_at_most_and_keeps_the_settings_of_c_local():
    runs = []

    def run(sql, companies):
        runs.append((sql, list(companies)))
        raise Refused(Rule.DATABASE, "permission denied for table stock_move")

    client = FakeClient(["```sql\nselect 1\n```"] * 3)
    raw = brut.RawPipeline("qwen", SCHEMA, client=client, run=run)
    trace, result = raw.draw(QUESTION, [1], seed=2, temperature=0.7)
    assert result is None and trace.sql is None and len(trace.attempts) == 3
    assert len(client.calls) == 3 == pipeline.MAX_CORRECTIONS + 1 and runs == [("select 1", [1])] * 3
    _, messages, options = client.calls[-1]
    assert (options.seed, options.temperature, options.num_predict) == (2, 0.7, llm.NUM_PREDICT_SQL)
    assert len(messages) == 6  # the prompt, then two corrections
    assert (trace.views, trace.examples) == ((), ())
    assert raw.last_answer is trace


def test_the_raw_pipeline_answers_the_first_query_that_runs():
    def run(sql, companies):
        return Result(["n"], [(4,)], sql, 0.01, False)

    raw = brut.RawPipeline(
        "qwen", SCHEMA, client=FakeClient(["```sql\nselect count(*) from stock_move\n```"]), run=run
    )
    assert raw.answer(QUESTION, [1]) == "select count(*) from stock_move"
    assert raw.last_answer.attempts[0].prompt_tokens == 100  # the tokens of the reply are kept
    with pytest.raises(IndexError):  # a failure of the model rises, as in the pipeline of C-local
        raw.answer(QUESTION, [1])


def test_the_raw_pipeline_stops_on_a_reply_without_a_query():
    raw = brut.RawPipeline("qwen", SCHEMA, client=FakeClient(["Je ne sais pas."]), run=lambda s, c: None)
    trace, result = raw.draw(QUESTION, [1], seed=1, temperature=0.7)
    assert (trace.sql, result, len(trace.attempts)) == (None, None, 1)


def test_a_prompt_too_long_is_refused_before_any_send():
    wide = {
        f"table_{n}": [
            {"colonne": f"colonne_{k}", "type": "integer", "cle": None, "libelle": "x" * 40}
            for k in range(60)
        ]
        for n in range(10)
    }
    raw = brut.RawPipeline("qwen", wide, client=llm.Client("http://127.0.0.1:9"), run=lambda s, c: None)
    with pytest.raises(llm.PromptTooLong):
        raw.answer(QUESTION, [1])


def test_the_raw_pipeline_never_reaches_the_sandbox_of_the_views(monkeypatch):
    monkeypatch.setattr(sandbox, "run", lambda *args, **kwargs: pytest.fail("the views were read"))
    raw = brut.RawPipeline(
        "qwen",
        SCHEMA,
        client=FakeClient(["```sql\nselect 1\n```"]),
        run=lambda s, c: Result(["n"], [(1,)], s, 0.0, False),
    )
    assert raw.answer(QUESTION, [1]) == "select 1"


class RecordingApi(llm.ApiClient):
    """An API client whose sends stay in memory, as the provider would receive them."""

    def __init__(self, text: str) -> None:
        super().__init__(llm.GROQ, mode="api", key="cle-de-test")
        self.text = text
        self.sent: list[list[dict]] = []

    def _post(self, key, payload):
        self.sent.append(payload["messages"])
        choice = {"message": {"content": self.text}, "finish_reason": "stop"}
        return 200, {"model": llm.GROQ.model, "choices": [choice], "usage": {}}, {}


def test_in_api_mode_a_data_error_of_the_raw_pipeline_is_sent_as_its_sqlstate_only():
    """Suite S10 of QR2 (SEC-06): the rule of the pipeline of the views, on the raw schema."""
    value = "Chaise de bureau FURN_7777"

    def run(sql, companies):
        raise Refused(Rule.DATABASE, f'invalid input syntax for type integer: "{value}"', sqlstate="22P02")

    client = RecordingApi("```sql\nselect name::text::int from product_template\n```")
    raw = brut.RawPipeline(llm.GROQ.model, SCHEMA, client=client, run=run)
    assert raw.answer(QUESTION, [1]) is None
    assert len(client.sent) == 3
    corrections = [messages[-1]["content"] for messages in client.sent[1:]]
    assert all(value not in correction and "SQLSTATE 22P02" in correction for correction in corrections)
