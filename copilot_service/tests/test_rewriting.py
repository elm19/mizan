"""The rewriting of a follow-up question (plan CP-01, lot 2, decisions 12 and 13). Without a model."""

import re
from datetime import UTC, date, datetime

import pytest
from mizan_text2sql import catalog, llm, rewriting, sandbox, systems
from mizan_text2sql.rewriting import Rewriter, Understood

TODAY = date(2026, 12, 16)  # a Wednesday
PREVIOUS = "Quel montant avons-nous livré en mars 2026 ?"
FOLLOW_UP = "Et le mois dernier ?"
COMPLETE = "Quel montant avons-nous livré en novembre 2026 ?"


def reply(text: str, done_reason: str = "stop") -> llm.Reply:
    return llm.Reply(text, (), 900, 30, 0.5, 0.0, 0.2, 0.3, "m", done_reason)


class FakeModel:
    """A model that gives one reply, or raises; it keeps what it was sent."""

    def __init__(self, answer: llm.Reply | Exception) -> None:
        self.answer = answer
        self.sent: list[dict] = []

    def chat(self, model, messages, *, options, tools=None):
        self.sent.append({"model": model, "messages": messages, "options": options, "tools": tools})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def rewrite(answer: llm.Reply | Exception | str, question: str = FOLLOW_UP) -> Understood:
    model = FakeModel(reply(answer) if isinstance(answer, str) else answer)
    return Rewriter(model).rewrite(question, PREVIOUS, today=TODAY)


def test_a_follow_up_becomes_the_question_the_model_writes():
    assert rewrite(f" {COMPLETE}\n") == Understood(COMPLETE)


@pytest.mark.parametrize(
    "text",
    [
        f"« {COMPLETE} »",
        f'"{COMPLETE}"',
        f"Question complète : {COMPLETE}",
        f"Nouvelle question complète : « {COMPLETE} »",
        f"\n\n{COMPLETE}\n\n",
    ],
)
def test_the_quotes_and_the_label_around_the_question_are_removed(text):
    assert rewrite(text) == Understood(COMPLETE)


@pytest.mark.parametrize(
    "text",
    [
        "Quel est le stock de « chaises »",
        "« Chaises » et « lampes » : quel stock pour « chaises »",
        'Quel est le stock des écrans 24"',
        "[E-COM11] Armoire avec portes : combien en stock ?",  # the name Odoo displays
    ],
)
def test_the_quotes_of_the_question_itself_are_kept(text):
    assert rewrite(text) == Understood(text)
    assert rewrite(f"« {text} »") == Understood(text)


def test_a_question_typed_on_several_lines_is_read_on_one():
    """A copy of it would else be « illisible », and the answer would warn of a failure there was not."""
    typed = "Quel est le stock de E-COM11\net de E-COM08 ?"
    model = FakeModel(reply("Quel est le stock de E-COM11 et de E-COM08 ?"))
    assert Rewriter(model).rewrite(typed, "Quel\nstock ?", today=TODAY) == Understood(typed)
    assert model.sent[0]["messages"][-1]["content"] == (
        "Question précédente : Quel stock ?\nNouvelle question : Quel est le stock de E-COM11 et de E-COM08 ?"
    )


def test_a_question_copied_but_for_its_spaces_case_or_apostrophes_stays_as_typed():
    typed = "Quel est  l’état du stock de l'article E-COM11 ?"
    assert rewrite("quel est l'état du stock de l'article E-COM11 ?", typed) == Understood(typed)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("", rewriting.EMPTY),
        (" \n ", rewriting.EMPTY),
        ("« »", rewriting.EMPTY),
        ("Question complète :", rewriting.EMPTY),
        ("x" * 1001, rewriting.TOO_LONG),
        (reply(COMPLETE, done_reason="length"), rewriting.TOO_LONG),  # cut before its end
        (f"{COMPLETE}\nLa suite porte sur le mois dernier.", rewriting.UNREADABLE),
        ("```sql\nselect 1\n```", rewriting.UNREADABLE),
        ("select sum(montant_ht) from v_ventes_jour", rewriting.UNREADABLE),
        ('{"question": "x"}', rewriting.UNREADABLE),
        ('["x"]', rewriting.UNREADABLE),
        ('[{"question": "x"}]', rewriting.UNREADABLE),
        ("2026", rewriting.UNREADABLE),
        (llm.LlmUnavailable("Ollama est injoignable"), rewriting.UNREACHABLE),
        (llm.LlmTimeout("Ollama n'a pas répondu en 60 s"), rewriting.TOO_SLOW),
        (llm.LlmHTTPError("Ollama a répondu 500"), rewriting.UNREACHABLE),
        (llm.PromptTooLong("invite trop longue"), rewriting.TOO_LONG),
        (llm.Truncated("invite tronquée"), rewriting.TOO_LONG),
        (ValueError("réponse qui n'est pas du JSON"), rewriting.UNREADABLE),
        (KeyError("function"), rewriting.UNREADABLE),
    ],
)
def test_the_question_typed_is_kept_when_the_rewriting_fails_and_the_reason_is_said(answer, reason):
    """Decision 13: never an error for the rewriting alone."""
    assert rewrite(answer) == Understood(FOLLOW_UP, failure=reason)


@pytest.mark.parametrize(
    ("typed", "written"),
    [
        (
            "Quels mois de 2025 la société 1 a-t-elle acheté plus qu'en janvier 2025 ?",
            "Quels mois de 2025 a-t-elle acheté plus qu'en janvier 2025 ?",
        ),
        ("Et FURN_0269 en 2025 ?", "Quel montant avons-nous livré en 2025 ?"),
        ("Et E-COM08 ?", "Quel montant de E-COM8 avons-nous livré en mars 2026 ?"),
        ("Plus de 1 000 unités", "Quel montant avons-nous livré en mars 2026, plus de 100 unités ?"),
        ("Et E-COM08 100 fois ?", "Quel montant avons-nous livré en mars 2026, 100 fois ?"),
        ("Et en 03/2025 ?", "Quel montant avons-nous livré en mars 2025 ?"),  # a known limit: no loss here
    ],
)
def test_a_rewriting_that_loses_a_number_is_refused(typed, written):
    """« la société 1 » lost, the question asks for every company (plan CP-01, lot 2, écart 14)."""
    assert rewriting.LOST_NUMBER == "nombre perdu"
    assert rewrite(written, typed) == Understood(typed, failure=rewriting.LOST_NUMBER)


@pytest.mark.parametrize(
    ("typed", "written"),
    [
        ("Et en novembre ?", "Quel montant avons-nous livré en novembre 2026 ?"),  # a number added
        ("Et FURN_0269 en 2025 ?", "Quel montant de FURN_0269 avons-nous livré en 2025 ?"),
        *(
            (f"Plus de 1{space}000 unités", "Quels articles avons-nous livrés à plus de 1000 unités ?")
            for space in (" ", "\u00a0", "\u202f", "\u2009")  # simple, no-break, narrow no-break, thin
        ),
        ("Plus de 1000 unités", "Quels articles avons-nous livrés à plus de 1\u202f000 unités ?"),
        ("Plus de 1 250 000 DH", "Quels articles avons-nous livrés pour plus de 1250000 DH ?"),
        ("Et E-COM08 100 fois ?", "Avons-nous livré 100 fois E-COM08 en mars 2026 ?"),
    ],
)
def test_a_rewriting_that_keeps_the_numbers_typed_is_accepted(typed, written):
    assert rewrite(written, typed) == Understood(written)


def test_a_rewriting_of_1000_characters_is_accepted():
    long = "Quel stock ? " + "x" * 987
    assert len(long) == 1000 and rewrite(long) == Understood(long)


def test_the_model_is_the_local_one_greedy_with_a_fixed_seed():
    """The options of the engine but its draws: another num_ctx would make Ollama load the model again."""
    model = FakeModel(reply(COMPLETE))
    Rewriter(model).rewrite(FOLLOW_UP, PREVIOUS, today=TODAY)
    (sent,) = model.sent
    assert sent["model"] == systems.REFERENCE_MODEL == "qwen2.5-coder:7b-instruct-q4_K_M"
    options = sent["options"]
    assert (options.temperature, options.seed, options.num_ctx) == (0.0, 0, llm.NUM_CTX)
    assert sent["tools"] is None


def test_the_rewriting_never_goes_to_an_api():
    for client in (llm.ApiClient(llm.GROQ, mode="api"), llm.ServiceClient([])):
        with pytest.raises(ValueError, match="local"):
            Rewriter(client)


# --- The prompt (decisions 12 and 13) ----------------------------------------------


def test_the_prompt_holds_the_two_questions_and_the_day_and_neither_row_nor_query():
    messages = rewriting.build_messages(FOLLOW_UP, PREVIOUS, TODAY)
    assert messages[0]["role"] == "system" and messages[-1]["role"] == "user"
    assert messages[-1]["content"] == f"Question précédente : {PREVIOUS}\nNouvelle question : {FOLLOW_UP}"
    sent = "\n".join(message["content"] for message in messages)
    for expected in ("16 décembre 2026", "novembre 2026", "du 7 au 13 décembre 2026", "2025"):
        assert expected in sent, expected
    lowered = sent.casefold()
    assert not re.search(r"\b(select|from|where|group by)\b", lowered)
    assert not any(view in lowered for view in sandbox.VIEWS)


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (
            date(2027, 1, 1),
            ("vendredi 1er janvier 2027", "Hier : 31 décembre 2026", "janvier 2027", "décembre 2026")
            + ("du 28 décembre 2026 au 3 janvier 2027", "du 21 au 27 décembre 2026"),
        ),
        (
            date(2026, 10, 31),
            ("samedi 31 octobre 2026", "septembre 2026", "du 26 octobre au 1er novembre 2026")
            + ("du 19 au 25 octobre 2026",),
        ),
    ],
)
def test_the_day_is_given_with_the_periods_it_makes(today, expected):
    """Written by the code: a model of 7 billion parameters counts badly."""
    system = rewriting.build_messages(FOLLOW_UP, PREVIOUS, today)[0]["content"]
    for text in expected:
        assert text in system, text


def test_the_periods_of_the_prompt_are_dates_the_proposals_accept():
    """« hier », rewritten « le mardi 15 décembre 2026 », would be refused for its day of the week."""
    for today in (TODAY, date(2027, 1, 1), date(2026, 10, 31)):
        periods = rewriting.periods(today)
        assert set(periods) >= {"Aujourd'hui", "Hier", "Cette semaine", "Le mois dernier", "Cette année"}
        for phrase, period in periods.items():
            question = f"Combien de propositions ont été validées : {period} ?"
            assert catalog.relative_period(question, today) is None, phrase


def test_the_day_is_that_of_the_service_by_default():
    model = FakeModel(reply(COMPLETE))
    before = datetime.now(UTC).date()
    Rewriter(model).rewrite(FOLLOW_UP, PREVIOUS)
    after = datetime.now(UTC).date()
    sent = model.sent[0]["messages"]
    assert sent in [rewriting.build_messages(FOLLOW_UP, PREVIOUS, day) for day in (before, after)]


def test_two_questions_of_1000_characters_fit_in_the_context():
    messages = rewriting.build_messages("é" * 1000, "é" * 1000, TODAY)
    assert llm.estimate_tokens(messages) + rewriting.NUM_PREDICT <= llm.NUM_CTX


def test_the_examples_of_the_prompt_name_nothing_of_the_set():
    """The measures of decision 16 would otherwise be made on questions the prompt answers."""
    import json

    pairs = [
        json.loads(line)
        for line in (systems.DEV.with_name("suites.jsonl")).read_text(encoding="utf-8").splitlines()
    ]
    texts = {pair[key] for pair in pairs for key in ("question", "complete")}
    texts |= {json.loads(line)["question"] for line in systems.DEV.read_text(encoding="utf-8").splitlines()}
    shown = "\n".join(message["content"] for message in rewriting.build_messages("?", "?", TODAY))
    assert len(pairs) == 40 and not [text for text in texts if text in shown]
