"""Prompts of the Text-to-SQL copilot: view descriptions, templates, SQL extraction, literals (CP-02, lot 1).

Without a base and without a model (plan CP-02, step 1.1): the migrations are read as files, and ``sandbox``
checks the queries built from a literal. Nothing here reaches PostgreSQL or Ollama.
"""

from datetime import date

import pytest
from mizan_text2sql import prompts, sandbox


def test_every_whitelisted_column_has_a_description() -> None:
    """Each column of ``sandbox.VIEW_COLUMNS`` gets a non-empty description from the migrations."""
    descriptions = prompts.view_descriptions()
    for view, columns in sandbox.VIEW_COLUMNS.items():
        assert view in descriptions
        description = descriptions[view]
        assert description.comment.strip()
        for column in columns.split():
            assert description.columns[column].strip()


def test_last_comment_wins() -> None:
    """A column redefined by 0004 keeps its latest comment, not the one of 0002 (section 2)."""
    ventes = prompts.view_descriptions()["v_ventes_jour"]
    # 0002 said "Quantité livrée aux clients ce jour-là"; 0004 insists on the quantity really moved.
    assert "réellement" in ventes.columns["quantite_livree"]
    assert "réellement déplacées" in ventes.comment


def test_a_required_column_without_comment_is_refused(tmp_path) -> None:
    """A column of ``required`` that no migration comments stops the reading, named (step 1.1)."""
    migration = tmp_path / "0001_essai.sql"
    migration.write_text(
        "comment on view mizan_analytics.v_essai is 'Vue d''essai';\n"
        "comment on column mizan_analytics.v_essai.a is 'Colonne A';\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"\bb\b"):
        prompts.view_descriptions(tmp_path, required={"v_essai": "a b"})


def test_a_commented_view_without_a_required_column_is_read(tmp_path) -> None:
    """The reading keeps the view comment and each commented column (apostrophes unescaped)."""
    migration = tmp_path / "0001_essai.sql"
    migration.write_text(
        "comment on view mizan_analytics.v_essai is 'Vue d''essai';\n"
        "comment on column mizan_analytics.v_essai.a is\n    'Colonne A, avec un point-virgule ; dedans';\n",
        encoding="utf-8",
    )
    descriptions = prompts.view_descriptions(tmp_path, required={"v_essai": "a"})
    assert descriptions["v_essai"].comment == "Vue d'essai"
    assert descriptions["v_essai"].columns["a"] == "Colonne A, avec un point-virgule ; dedans"


def test_sql_literal_escapes_a_quote() -> None:
    """A single quote is doubled, the value kept; standard_conforming_strings is on in the sandbox."""
    assert prompts.sql_literal("O'Brien") == "'O''Brien'"
    assert prompts.sql_literal("'; delete from x; --") == "'''; delete from x; --'"


def test_sql_literal_types() -> None:
    """Integers, dates and booleans become their PostgreSQL literals."""
    assert prompts.sql_literal(5) == "5"
    assert prompts.sql_literal(date(2026, 1, 1)) == "date '2026-01-01'"


@pytest.mark.parametrize("value", ["O'Brien", "'; delete from x; --"])
def test_a_query_built_from_a_literal_passes_the_sandbox(value) -> None:
    """An argument rendered as a literal is one value, whatever it holds (decision 14)."""
    query = f"select reference from v_achats_lignes where fournisseur = {prompts.sql_literal(value)}"
    sandbox.analyse(query)  # does not raise: the literal is a single string, not an injection


def test_extract_sql_takes_the_last_block() -> None:
    """The query is the last ```sql block of the answer (decision 3)."""
    text = "D'abord ```sql\nselect 1\n``` puis ```sql\nselect 2\n```"
    assert prompts.extract_sql(text) == "select 2"


def test_extract_sql_falls_back_to_answer_tag() -> None:
    """Without a ```sql block, the content of an <answer> tag is the query."""
    assert prompts.extract_sql("Réflexion <answer>select 3</answer>") == "select 3"


def test_a_block_wins_over_an_answer_tag() -> None:
    """A ```sql block is preferred to an <answer> tag when both are present."""
    assert prompts.extract_sql("<answer>select 3</answer>\n```sql\nselect 4\n```") == "select 4"


def test_extract_sql_without_a_query() -> None:
    """A reply with neither a block nor an <answer> tag has no query."""
    assert prompts.extract_sql("Je ne sais pas répondre.") is None


@pytest.mark.parametrize("template", prompts.TEMPLATES)
def test_a_template_names_postgresql_the_views_and_the_question(template) -> None:
    """Each template names PostgreSQL, the five views evaluated and the question (step 1.1)."""
    question = "Combien d'Armoires (E-COM11) la société 1 a-t-elle livrées en octobre 2026 ?"
    content = "\n".join(message["content"] for message in prompts.build_messages(question, template=template))
    assert "PostgreSQL" in content
    for view in prompts.PROMPT_VIEWS:
        assert view in content
    assert question in content


def test_the_prompts_keep_the_five_views_evaluated() -> None:
    """Plan CP-01, decision 4: a view added to the sandbox enters no prompt of the systems measured."""
    assert sandbox.VIEWS[:5] == prompts.PROMPT_VIEWS
    assert prompts.PROMPT_VIEWS == (
        "v_stock_niveau",
        "v_ventes_jour",
        "v_achats_lignes",
        "v_fournisseurs_perf",
        "v_commandes_en_cours",
    )
    built = [prompts.views_ddl(), prompts.views_ddl(views=sandbox.VIEWS)]
    for template in prompts.TEMPLATES:
        built.append(str(prompts.build_messages("Combien ?", template=template)))
        built.append(
            str(
                prompts.build_pipeline_messages(
                    "Combien ?", views=sandbox.VIEWS, examples=[], template=template
                )
            )
        )
    for text in built:
        assert all(view in text for view in prompts.PROMPT_VIEWS)
        assert "v_propositions" not in text


def test_the_reasoning_template_asks_to_reason_first() -> None:
    """The reasoning template, for OmniSQL and Arctic, asks a step-by-step before the query (decision 3)."""
    question = "Combien d'unités la société 1 a-t-elle livrées ?"
    sql_only = "\n".join(m["content"] for m in prompts.build_messages(question, template=prompts.SQL_ONLY))
    reasoning = "\n".join(m["content"] for m in prompts.build_messages(question, template=prompts.REASONING))
    assert sql_only != reasoning
    assert "raisonne" in reasoning.lower()


def test_a_template_never_holds_a_result_row() -> None:
    """The prompt describes the views by their comments only, never a line of result (decision 3)."""
    # build_messages takes a question alone: there is no parameter by which a result could enter.
    import inspect

    parameters = set(inspect.signature(prompts.build_messages).parameters)
    assert not parameters & {"rows", "result", "results", "resultat", "resultats"}


# --- Pipeline messages (lot 2, étape 2.1) -----------------------------------


def test_views_ddl_can_render_a_subset() -> None:
    """``views_ddl`` renders only the views asked, in the order of ``PROMPT_VIEWS`` (decision 7)."""
    ddl = prompts.views_ddl(views=["v_ventes_jour"])
    assert "create view mizan_analytics.v_ventes_jour" in ddl
    assert "v_achats_lignes" not in ddl


def test_pipeline_messages_hold_the_selected_views_and_examples() -> None:
    """The pipeline prompt names PostgreSQL, the selected views, the examples and the question (dec. 7)."""
    examples = [("Combien d'unités livrées en mai ?", "select sum(quantite_livree) from v_ventes_jour")]
    messages = prompts.build_pipeline_messages(
        "Quantités livrées en octobre 2026 ?", views=["v_ventes_jour"], examples=examples
    )
    content = "\n".join(message["content"] for message in messages)
    assert "PostgreSQL" in content
    assert "v_ventes_jour" in content
    assert "v_achats_lignes" not in content  # a view left out of the selection is not described
    assert "Combien d'unités livrées en mai ?" in content
    assert "select sum(quantite_livree) from v_ventes_jour" in content
    assert "Quantités livrées en octobre 2026 ?" in content


def test_pipeline_messages_without_examples() -> None:
    """Without examples, the prompt still names the views and the question, and no example block."""
    messages = prompts.build_pipeline_messages("Combien ?", views=["v_stock_niveau"], examples=[])
    content = "\n".join(message["content"] for message in messages)
    assert "v_stock_niveau" in content
    assert "Combien ?" in content


def test_correction_messages_hold_the_faulty_query_and_the_error() -> None:
    """A correction turn carries the faulty query and the error message, never a result row (decision 7)."""
    base = prompts.build_pipeline_messages("Combien ?", views=["v_ventes_jour"], examples=[])
    messages = prompts.correction_messages(
        base, faulty_sql="select mauvaise_colonne from v_ventes_jour", error="database: colonne inconnue"
    )
    content = "\n".join(message["content"] for message in messages)
    assert "select mauvaise_colonne from v_ventes_jour" in content
    assert "colonne inconnue" in content
    assert messages[: len(base)] == base  # the base conversation is kept, the turns are appended


# --- Pipeline with the reasoning template: pipeline-arctic (plan QR2, lot 1, decision 4) ---


def test_the_pipeline_messages_of_the_reasoning_template_ask_to_reason_then_give_the_query() -> None:
    """Arctic gets the selected views and the examples, then « reasoning then SQL » (decision 4 of QR2)."""
    examples = [("Combien d'unités livrées en mai ?", "select sum(quantite_livree) from v_ventes_jour")]
    arguments = {"views": ["v_ventes_jour"], "examples": examples}
    sql_only = prompts.build_pipeline_messages("Combien ?", **arguments)
    reasoning = prompts.build_pipeline_messages("Combien ?", template=prompts.REASONING, **arguments)
    assert sql_only == prompts.build_pipeline_messages("Combien ?", template=prompts.SQL_ONLY, **arguments)
    system = reasoning[0]["content"]
    assert system.endswith(
        "Raisonne pas à pas, puis donne la requête finale dans un unique bloc ```sql``` "
        "(ou dans une balise <answer>…</answer>)."
    )
    assert "Réponds uniquement par la requête" not in system
    assert sql_only[0]["content"].endswith("Réponds uniquement par la requête, dans un bloc ```sql```.")
    # Everything before the last instruction is the same: views, rules and examples.
    assert system.rpartition("\n")[0] == sql_only[0]["content"].rpartition("\n")[0]
    assert reasoning[1:] == sql_only[1:]
    with pytest.raises(ValueError, match="gabarit"):
        prompts.build_pipeline_messages("Combien ?", template="autre", **arguments)
