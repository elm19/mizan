"""Shared catalogue of fixed queries, lexicon and mention search (plan CP-05, lot 5, decisions 3 and 4).

Without a base: a fake sandbox gives the rows of the lexicon queries (``conftest.py``). Every entry of the
catalogue, rendered with valid values, passes ``sandbox.analyse``; a call that breaks a rule is refused with
its reason.
"""

import itertools
from datetime import UTC, date, datetime

import pytest
from mizan_text2sql import catalog, sandbox
from mizan_text2sql.catalog import Call, CallRefused

# --- Normalization (decision 4) ---------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Chaises de Conférence", "chaise de conference"),
        ("Bureaux d’angle", "bureau d'angle"),  # typographic apostrophe, plural in x
        ("Écrans  anti-bruit noirs", "ecran anti-bruit noir"),  # spaces unified
        ("  Lampe   de bureau ", "lampe de bureau"),
        ("E-COM11 et FURN_0269", "e-com11 et furn_0269"),
    ],
)
def test_the_normalization_folds_case_accents_apostrophes_spaces_and_simple_plurals(text, expected):
    assert catalog.normalize(text) == expected


# --- Lexicon, read by a fake sandbox (decision 4) ----------------------------


def test_the_lexicon_is_read_through_the_sandbox_on_companies_1_to_3(fake_run):
    calls = []
    lexicon = catalog.Lexicon.read(fake_run(calls))
    assert {sql for sql, _ in calls} == set(catalog.LEXICON_QUERIES.values())
    assert all(companies == [1, 2, 3] for _, companies in calls)
    assert lexicon.supplier("Wood Corner") == "Wood Corner"
    for sql in catalog.LEXICON_QUERIES.values():
        sandbox.analyse(sql)  # each query passes the sandbox


def test_a_reference_is_recognized_as_it_is_whatever_its_case(lexicon):
    assert lexicon.article("E-COM11") == {1}
    assert lexicon.article("furn_0269") == {5}
    assert lexicon.article("E-COM1") is None


def test_a_name_designates_every_variant_that_carries_it_exactly(lexicon):
    assert lexicon.article("Chaise de conférence") == {2, 3}
    assert lexicon.article("chaises de conference") == {2, 3}  # normalized: case, accents, plural
    assert lexicon.article("Chaise de bureau noire") == {5}
    assert lexicon.article("Chaise") is None  # no article carries that name exactly
    assert lexicon.article("Grand bureau") == {7}  # an article without reference keeps its name


def test_a_supplier_or_partner_is_its_whole_name_or_a_unique_start_of_it(lexicon):
    assert lexicon.supplier("gemini furniture") == "Gemini Furniture"
    assert lexicon.supplier("Gemini") == "Gemini Furniture"
    assert lexicon.supplier("Acme") is None  # two suppliers start so: ambiguous
    assert lexicon.supplier("Acme Corporation") == "Acme Corporation"
    assert lexicon.supplier("Furniture") is None  # the end of a name is not its start
    assert lexicon.partner("Lumber") == "Lumber Inc"
    assert lexicon.partner("Acme Corporation") is None  # a supplier, not a partner of an order in progress


def test_the_mentions_of_a_question_are_found(lexicon):
    mentions = lexicon.mentions(
        "Combien de chaises de bureau noires (FURN_0269) et de chaises de conférence Gemini a-t-il "
        "livrées à Chicago ?"
    )
    assert {mention.ids for mention in mentions.articles} == {frozenset({5}), frozenset({2, 3})}
    assert frozenset({4}) not in {mention.ids for mention in mentions.articles}  # the longest name wins
    assert mentions.article_ids == {2, 3, 5}
    assert mentions.suppliers == ("Gemini Furniture",)
    assert mentions.partners == ("Gemini Furniture",)
    assert mentions.companies == (3,)


def test_an_ambiguous_or_unknown_mention_is_not_resolved(lexicon):
    mentions = lexicon.mentions(
        "Quelles chaises Acme et Zorglub ont livré à San Francisco, e-com13 compris ?"
    )
    assert mentions.suppliers == ()  # Acme: two suppliers; Zorglub: none
    assert [mention.ids for mention in mentions.articles] == [frozenset({3})]  # a reference in lower case
    assert mentions.companies == (1,)


def test_the_lazy_lexicon_is_read_once_at_first_use(fake_run):
    calls = []
    lazy = catalog.LazyLexicon(fake_run(calls))
    assert calls == []  # built without reading anything
    assert lazy.get().article("E-COM11") == {1}
    lazy.get()
    assert len(calls) == len(catalog.LEXICON_QUERIES)


# --- Catalogue (decision 3) ---------------------------------------------------


def test_the_catalogue_has_at_most_20_entries_and_no_function_is_apart():
    assert 0 < len(catalog.CATALOG) <= 20
    assert catalog.NO_FUNCTION not in catalog.CATALOG
    names = [schema["function"]["name"] for schema in catalog.tool_schemas()]
    assert names == [*(entry.name for entry in catalog.ENTRIES), catalog.NO_FUNCTION]


def test_the_queries_on_the_proposals_are_apart_from_the_15_entries_measured():
    """Plan CP-01, decisions 4 and 5: B measured keeps its 15 tools; the 2 others are offered on request."""
    assert len(catalog.ENTRIES) == 15
    proposals = [entry.name for entry in catalog.PROPOSAL_ENTRIES]
    assert proposals == ["propositions", "bilan_propositions"]
    assert list(catalog.CATALOG) == [*(entry.name for entry in catalog.ENTRIES), *proposals]
    offered = catalog.tool_schemas((*catalog.ENTRIES, *catalog.PROPOSAL_ENTRIES))
    assert offered[:15] == catalog.tool_schemas()[:15] and offered[-1] == catalog.tool_schemas()[-1]
    assert [schema["function"]["name"] for schema in offered[15:17]] == proposals and len(offered) == 18


def _check_schema(schema: dict) -> None:
    assert schema["type"] == "function"
    function = schema["function"]
    assert function["name"] and function["description"]
    parameters = function["parameters"]
    assert parameters["type"] == "object"
    assert set(parameters["required"]) <= set(parameters["properties"])
    for prop in parameters["properties"].values():
        assert prop["type"] in ("string", "integer", "array")
        if prop["type"] == "array":
            assert prop["items"] == {"type": "string"}


def test_every_tool_schema_is_well_formed():
    for name, entry in catalog.CATALOG.items():
        schema = entry.tool_schema()
        _check_schema(schema)
        properties = schema["function"]["parameters"]["properties"]
        assert schema["function"]["name"] == name
        assert list(properties) == [slot.name for slot in entry.slots]
        for slot in entry.slots:
            if slot.kind == catalog.CHOICES:
                assert properties[slot.name]["enum"] == list(slot.options)
            if slot.kind == catalog.NUMBER:
                assert (properties[slot.name]["minimum"], properties[slot.name]["maximum"]) == (1, 20)
        required = [slot.name for slot in entry.slots if slot.required]
        assert schema["function"]["parameters"]["required"] == required
    none = catalog.tool_schemas()[-1]
    _check_schema(none)
    assert none["function"]["name"] == catalog.NO_FUNCTION
    assert none["function"]["parameters"]["properties"] == {}


def _value(slot):
    """A valid value of ``slot``, resolved by the lexicon of ``conftest.py``."""
    if slot.kind == catalog.ARTICLES:
        return ["E-COM11", "Chaise de conférence"]
    if slot.kind == catalog.SUPPLIER:
        return "Gemini"
    if slot.kind == catalog.PARTNER:
        return "Lumber"
    if slot.kind == catalog.START:
        return "2025-01-01"
    if slot.kind == catalog.END:
        return "2025-07-01"
    if slot.kind == catalog.NUMBER:
        return 3
    return slot.options[0]


def _calls(entry):
    """Calls of ``entry``: required slots only, then every slot with each option of each list in turn."""
    required = {slot.name: _value(slot) for slot in entry.slots if slot.required}
    every = {slot.name: _value(slot) for slot in entry.slots}
    yield Call(entry.name, required)
    for slot in entry.slots:
        for option in slot.options:
            yield Call(entry.name, {**every, slot.name: option})


@pytest.mark.parametrize("name", list(catalog.CATALOG))
def test_each_entry_rendered_with_valid_values_passes_the_sandbox(name, lexicon):
    for call in _calls(catalog.CATALOG[name]):
        sql = catalog.render(call, lexicon)
        sandbox.analyse(sql)  # the sandbox runs it as the copilot's role


def test_each_option_of_each_entry_gives_its_own_query(lexicon):
    """A closed list changes the query: no option is silently ignored."""
    for entry in catalog.CATALOG.values():
        every = {slot.name: _value(slot) for slot in entry.slots}
        for slot in entry.slots:
            rendered = [
                catalog.render(Call(entry.name, {**every, slot.name: option}), lexicon)
                for option in slot.options
            ]
            for first, second in itertools.combinations(rendered, 2):
                assert first != second, (entry.name, slot.name)


def proposals(lexicon, **arguments) -> str:
    return catalog.render(Call("propositions", arguments), lexicon)


def test_the_proposals_are_listed_from_the_latest_or_by_rising_confidence(lexicon):
    """Plan CP-01, decision 5: a period, a state, articles and a supplier filter the list."""
    everything = proposals(lexicon)
    assert " where " not in everything
    assert everything.endswith("order by date_proposition desc, proposition_id desc")
    assert proposals(lexicon, etat="toutes", ordre="recentes") == everything
    rejected = proposals(
        lexicon,
        etat="rejetee",
        articles=["E-COM13"],
        fournisseur="Gemini",
        debut="2026-12-01",
        fin="2027-01-01",
    )
    assert "etat = 'rejetee'" in rejected and "article_id in (3)" in rejected
    assert "fournisseur = 'Gemini Furniture'" in rejected
    assert "date_proposition >= date '2026-12-01' and date_proposition < date '2027-01-01'" in rejected
    doubtful = proposals(lexicon, ordre="confiance_croissante")
    assert doubtful.endswith("order by confiance, date_proposition desc, proposition_id desc")


def test_the_balance_of_the_proposals_counts_each_state_and_the_part_validated_as_is(lexicon):
    """In total, by article or by supplier; the part is that of the proposals decided, empty without any."""

    def balance(**arguments) -> str:
        return catalog.render(Call("bilan_propositions", arguments), lexicon)

    total = balance()
    assert balance(par="total") == total and " group by " not in total
    for state in ("proposee", "validee", "modifiee", "rejetee"):
        assert f"count(*) filter (where etat = '{state}')" in total
    assert "nullif(count(*) filter (where etat <> 'proposee'), 0)" in total
    assert " group by article_id, article, reference" in balance(par="article")
    assert " group by fournisseur_id, fournisseur" in balance(
        par="fournisseur", debut="2026-12-01", fin="2027-01-01"
    )


def test_a_proposal_filter_out_of_its_list_or_without_the_end_of_its_period_is_refused(lexicon):
    with pytest.raises(CallRefused) as refusal:
        proposals(lexicon, etat="confirmee")
    assert refusal.value.reason == catalog.CHOICE
    with pytest.raises(CallRefused) as refusal:
        proposals(lexicon, debut="2026-12-01")
    assert refusal.value.reason == catalog.MISSING


def test_a_period_the_question_does_not_write_is_refused_for_the_proposals(lexicon):
    """The prompt of B gives the end of the history, 2026-10-31, and no date of the day: the model invents a
    period, and the proposals, made after, would vanish. Its years must be written in the question."""

    def render(question: str, debut: str, fin: str, name: str = "bilan_propositions") -> str:
        return catalog.render(Call(name, {"debut": debut, "fin": fin}), lexicon, question=question)

    for question, debut, fin in (
        ("Quelles propositions sont à décider ?", "2024-11-01", "2026-10-31"),
        ("Combien de propositions validées en novembre 2025 ?", "2025-11-01", "2026-10-31"),  # the end
        ("Combien de propositions validées en janvier 2026 ?", "2025-11-01", "2026-02-01"),  # the start
        ("Les propositions de la commande P20261 ?", "2026-01-01", "2027-01-01"),  # a number, not a year
    ):
        for name in ("propositions", "bilan_propositions"):
            with pytest.raises(CallRefused) as refusal:
                render(question, debut, fin, name)
            assert refusal.value.reason == catalog.ANCHOR, question
    for question, debut, fin in (
        ("Combien de propositions ont été validées en décembre 2026 ?", "2026-12-01", "2027-01-01"),
        ("Les propositions de l'année 2026 ?", "2026-01-01", "2027-01-01"),
        ("Et de novembre 2026 au 15 janvier 2027 ?", "2026-11-01", "2027-01-16"),
        ("Entre le 2026-12-01 et le 2026-12-15 ?", "2026-12-01", "2026-12-16"),
    ):
        assert f"date_proposition >= date '{debut}'" in render(question, debut, fin)


def test_a_filter_the_question_writes_and_the_call_leaves_out_is_refused_for_the_proposals(lexicon):
    """Without it, the count or the list of every proposal would pass for the answer, with confidence."""
    every = Call("propositions", {}), Call("bilan_propositions", {})
    for question in (
        "Combien de propositions validées depuis novembre 2026 ?",
        "Combien de propositions ont été validées en décembre 2026 ?",
        "Combien de propositions en août ?",
        "Les propositions du 12/12 ?",
        "Combien de propositions pour Gemini Furniture ont été rejetées ?",
        "Les propositions d'ACME MOBILIER ?",
        "Combien de propositions pour les chaises de conférence ?",
        "Combien de propositions pour E-COM11 ?",
    ):
        for call in every:
            with pytest.raises(CallRefused) as refusal:
                catalog.render(call, lexicon, question=question)
            assert refusal.value.reason == catalog.ANCHOR, question
    for question in (
        "Quelles propositions sont à décider ?",
        "Quelles sont les dernières propositions, mais les moins sûres d'abord ?",
        "Quelle part des propositions est validée telle quelle, par fournisseur ?",
        "Quels articles ont le plus de propositions rejetées ?",
    ):
        for call in every:
            assert catalog.render(call, lexicon, question=question) == catalog.render(call, lexicon)


def test_the_articles_of_a_call_are_all_those_of_the_question_for_the_proposals(lexicon):
    def render(question: str, **arguments) -> str:
        return catalog.render(Call("propositions", arguments), lexicon, question=question)

    both = "Les propositions pour E-COM11 et FURN_0269, chez Gemini Furniture ?"
    assert "article_id in (1, 5)" in render(
        both, articles=["E-COM11", "FURN_0269"], fournisseur="Gemini Furniture"
    )
    chairs = "Les propositions pour les chaises de conférence ?"  # two variants, E-COM12 and E-COM13
    assert "article_id in (2, 3)" in render(chairs, articles=["chaises de conférence"])
    for question, arguments in (
        (both, {"articles": ["E-COM11"], "fournisseur": "Gemini Furniture"}),
        (both, {"articles": ["E-COM11", "FURN_0269"]}),
        (chairs, {"articles": ["E-COM12"]}),
    ):
        with pytest.raises(CallRefused) as refusal:
            render(question, **arguments)
        assert refusal.value.reason == catalog.ANCHOR


def test_a_period_that_needs_the_date_of_the_day_is_refused_for_the_proposals(lexicon):
    """« depuis décembre 2026 », asked in January 2027: an end at the last year written loses January."""
    for question in (
        "Les propositions depuis décembre 2026 ?",
        "Les propositions de ce mois, décembre 2026 ?",
    ):
        call = Call("propositions", {"debut": "2026-12-01", "fin": "2027-01-01"})
        with pytest.raises(CallRefused) as refusal:
            catalog.render(call, lexicon, question=question)
        assert refusal.value.reason == catalog.ANCHOR


# --- Dates of the questions on the proposals (plan CP-01, decision 17) --------------

WEDNESDAY, NEW_YEAR, MARCH = date(2026, 12, 16), date(2027, 1, 1), date(2026, 3, 1)  # Friday, then Sunday
PERIODS = [
    (WEDNESDAY, "aujourd'hui", "2026-12-16", "2026-12-17"),
    (WEDNESDAY, "aujourdhui", "2026-12-16", "2026-12-17"),
    (WEDNESDAY, "hier", "2026-12-15", "2026-12-16"),
    (WEDNESDAY, "cette semaine", "2026-12-14", "2026-12-21"),
    (WEDNESDAY, "la semaine dernière", "2026-12-07", "2026-12-14"),
    (WEDNESDAY, "ce mois-ci", "2026-12-01", "2027-01-01"),
    (WEDNESDAY, "ce mois", "2026-12-01", "2027-01-01"),
    (WEDNESDAY, "au cours du mois en cours", "2026-12-01", "2027-01-01"),
    (WEDNESDAY, "le mois dernier", "2026-11-01", "2026-12-01"),
    (WEDNESDAY, "cette année", "2026-01-01", "2027-01-01"),
    (WEDNESDAY, "dans l'année en cours", "2026-01-01", "2027-01-01"),
    (WEDNESDAY, "l'année dernière", "2025-01-01", "2026-01-01"),
    (WEDNESDAY, "l’an dernier", "2025-01-01", "2026-01-01"),
    (WEDNESDAY, "sur les 7 derniers jours", "2026-12-10", "2026-12-17"),
    (WEDNESDAY, "ces 2 dernières semaines", "2026-12-07", "2026-12-17"),
    (WEDNESDAY, "les trois derniers mois", "2026-10-01", "2026-12-17"),
    (WEDNESDAY, "des derniers 12 mois", "2026-01-01", "2026-12-17"),
    (NEW_YEAR, "aujourd'hui", "2027-01-01", "2027-01-02"),
    (NEW_YEAR, "hier", "2026-12-31", "2027-01-01"),
    (NEW_YEAR, "cette semaine", "2026-12-28", "2027-01-04"),
    (NEW_YEAR, "la semaine dernière", "2026-12-21", "2026-12-28"),
    (NEW_YEAR, "ce mois-ci", "2027-01-01", "2027-02-01"),
    (NEW_YEAR, "le mois dernier", "2026-12-01", "2027-01-01"),
    (NEW_YEAR, "l'an dernier", "2026-01-01", "2027-01-01"),
    (NEW_YEAR, "les 3 derniers mois", "2026-11-01", "2027-01-02"),
    (MARCH, "hier", "2026-02-28", "2026-03-01"),
    (MARCH, "cette semaine", "2026-02-23", "2026-03-02"),
    (MARCH, "le mois dernier", "2026-02-01", "2026-03-01"),
    (MARCH, "les trente derniers jours", "2026-01-31", "2026-03-02"),
]


@pytest.mark.parametrize(("today", "phrase", "start", "end"), PERIODS)
def test_a_relative_date_gives_its_period_whatever_the_call_says(today, phrase, start, end, lexicon):
    """The model does not know the day: its period is replaced, also when it is wrong, cut or no date."""
    expected = f"date_proposition >= date '{start}' and date_proposition < date '{end}'"
    for question in (f"Quelles propositions ont été rejetées {phrase} ?", f"{phrase.upper()}, les rejets ?"):
        for name in ("propositions", "bilan_propositions"):
            for arguments in (
                {},
                {"debut": "2023-04-01", "fin": "2023-05-01"},
                {"debut": "2026-12-01"},
                {"debut": "ce mois-ci", "fin": None},
                {"debut": "2026-12-31", "fin": "2026-01-01"},
            ):
                call = Call(name, dict(arguments))  # a copy: else the comparison below is of one object
                sql = catalog.render(call, lexicon, question=question, today=today)
                assert expected in sql, (question, arguments)
                assert call.arguments == arguments  # the trace keeps the call as the model wrote it


def test_a_relative_date_may_follow_est_ce_que(lexicon):
    for question in ("Est-ce que ce mois-ci l'acheteur en a rejeté ?", "Est-ce qu'hier il y en a eu ?"):
        sql = catalog.render(Call("propositions", {}), lexicon, question=question, today=WEDNESDAY)
        assert "date_proposition >= date '2026-12-" in sql, question


def test_the_day_of_the_periods_is_the_utc_day_of_the_service(lexicon):
    before = datetime.now(UTC).date()
    sql = catalog.render(Call("propositions", {}), lexicon, question="Les propositions d'aujourd'hui ?")
    after = datetime.now(UTC).date()
    assert any(f"date_proposition >= date '{day}'" in sql for day in (before, after))


@pytest.mark.parametrize(
    "phrase",
    [
        "depuis hier",
        "depuis le début",
        "il y a deux semaines",
        "il y a peu",
        "il y a longtemps",
        "du mois",
        "de la semaine",
        "du jour",
        "à ce jour",
        "au T4",
        "au 4e trimestre",
        "au quatrième trimestre",
        "ce trimestre",
        "au S1",
        "ce semestre",
        "lundi",
        "les vendredis",
        "dimanche dernier",
        "cet été",
        "l'été dernier",
        "en été",
        "cet hiver",
        "au printemps",
        "à l'automne",
        "récemment",
        "dernièrement",
        "ces derniers temps",
        "avant-hier",
        "avant hier",
        "jusqu'à hier",
        "au début de cette année",
        "fin du mois dernier",
        "à partir d'aujourd'hui",
        "dès hier",
        "demain",
        "ce matin",
        "le week-end dernier",
        "ces dernières 24 heures",
        "la semaine passée",
        "le mois précédent",
        "le mois prochain",
        "ce mois-là",
        "cette année-là",
        "les derniers jours",
        "les quelques derniers mois",
        "les 0 derniers jours",
        "les 3 derniers trimestres",
        "par mois",
        "hier et aujourd'hui",
        "ce mois-ci et le mois dernier",
        "ce mois-ci, en décembre 2026",
        "les 3 derniers mois de 2025",
        "depuis décembre 2026",
        "avant le 15 décembre 2026",
        "après décembre 2026",
        "à partir de décembre 2026",
        "dès décembre 2026",
        "jusqu'au 15 décembre 2026",
        "début décembre 2026",
        "à la mi-décembre 2026",
        "fin 2026",
        "du 15",
        "le 3 du mois dernier",
        "hier après 15 h",
        "les cent trente derniers jours",
        "les 1 200 derniers jours",
        "les 2 ou 3 derniers mois",
        "les 2,5 derniers mois",
        "dans le bilan mensuel",
        "et plus anciennes que le mois dernier",
        "au plus tard hier",
        "d'ici la semaine dernière",
        "hormis hier",
        "excepté ce mois-ci",
        "autant que le mois dernier",
        "par rapport au mois dernier",
        "contre 3 l'an dernier",
        "ce mois là",
        "cette semaine passée",
        "les 10 derniers jours ouvrés",
        "les 3 derniers mois complets",
        "ce mois-ci exclu",
        "d'aujourd'hui-même",
        "en nov.",
        "en déc",
        "en sept.",
        "fin sept. 2026",
        "avant le 3 déc. 2026",
        "à Noël",
        "à la Toussaint",
        "cet exercice",
        "durant l'exercice en cours",
    ],
)
def test_any_other_time_phrase_is_refused_with_or_without_a_period(phrase, lexicon):
    """An abstention, never the figure of every proposal nor that of a period the model made up."""
    for question in (f"Quelles propositions ont été rejetées {phrase} ?", f"{phrase}, combien de rejets ?"):
        for name in ("propositions", "bilan_propositions"):
            for arguments in ({}, {"debut": "2026-12-01", "fin": "2027-01-01"}):
                with pytest.raises(CallRefused) as refusal:
                    catalog.render(Call(name, arguments), lexicon, question=question, today=WEDNESDAY)
                assert refusal.value.reason == catalog.ANCHOR, question


def test_a_question_without_a_time_phrase_is_not_taken_for_a_dated_one(lexicon):
    """« été », « mais », « il y a », « dernières », « des », « a décidé » are no dates."""
    for question in (
        "Quelles propositions ont été rejetées ?",
        "Quelles sont les dernières propositions, mais les moins sûres d'abord ?",
        "Est-ce qu'il y a des propositions à décider ?",
        "Il y a combien de propositions à décider ?",
        "Y a-t-il des propositions modifiées après coup ?",
        "Les 10 dernières propositions ?",
        "Les sept propositions les moins sûres ?",
        "Les propositions les plus récentes, la fin de la liste d'abord ?",
        "Les propositions actuellement à décider ?",
        "La proposition n° 12, avant les autres ?",
        "Celles que l'acheteur a modifiées plus que les autres ?",
    ):
        for name in ("propositions", "bilan_propositions"):
            sql = catalog.render(Call(name, {}), lexicon, question=question, today=WEDNESDAY)
            assert sql == catalog.render(Call(name, {}), lexicon), question


def test_the_last_day_of_a_month_or_a_year_written_without_a_day_counts(lexicon):
    """« en 2026 », an end at 31 December, excluded: the proposals of that day would be lost."""

    def render(question: str, debut: str, fin: str) -> str:
        call = Call("bilan_propositions", {"debut": debut, "fin": fin})
        return catalog.render(call, lexicon, question=question, today=WEDNESDAY)

    for question, debut, fin, end in (
        ("Combien de propositions en décembre 2026 ?", "2026-12-01", "2026-12-31", "2027-01-01"),
        ("Combien de propositions au mois de décembre 2026 ?", "2026-12-01", "2026-12-31", "2027-01-01"),
        ("Combien de propositions en 2026 ?", "2026-01-01", "2026-12-31", "2027-01-01"),
        ("Combien de propositions dans l'année 2026 ?", "2026-01-01", "2026-12-31", "2027-01-01"),
        ("Combien de propositions en février 2026 ?", "2026-02-01", "2026-02-28", "2026-03-01"),
        ("Combien de propositions en 02/2026 ?", "2026-02-01", "2026-02-28", "2026-03-01"),
        ("Combien de propositions en décembre 2026 ?", "2026-12-01", "2027-01-01", "2027-01-01"),
        ("Combien de propositions en sept. 2026 ?", "2026-09-01", "2026-09-30", "2026-10-01"),
        # a day is written: the end is that of the call
        ("Les propositions du 1er au 31 décembre 2026 ?", "2026-12-01", "2026-12-31", "2026-12-31"),
        ("Les propositions du 2026-12-01 au 2026-12-31 ?", "2026-12-01", "2026-12-31", "2026-12-31"),
        ("Les propositions du 1er au 31 déc. 2026 ?", "2026-12-01", "2026-12-31", "2026-12-31"),
        ("Les propositions du 1/12 au 31/12/2026 ?", "2026-12-01", "2026-12-31", "2026-12-31"),
    ):
        assert f"date_proposition < date '{end}'" in render(question, debut, fin), question


def test_the_dates_of_the_entries_measured_stay_those_of_the_call(lexicon):
    """Decision 17 is for the two entries on the proposals: B answers as QR2 measured it."""
    call = Call("ventes_total", {"mesure": "montant_ht", "debut": "2026-03-01", "fin": "2026-03-31"})
    for phrase in ("le mois dernier", "hier", "depuis mars", "en mars 2026", "cette semaine"):
        question = f"Combien avons-nous livré {phrase} ?"
        sql = catalog.render(call, lexicon, question=question, today=WEDNESDAY)
        assert sql == catalog.render(call, lexicon)
    halves = Call("achats_total", {"mesure": "montant", "debut": "2026-03-01"})
    with pytest.raises(CallRefused) as refusal:
        catalog.render(halves, lexicon, question="Nos achats du mois dernier ?", today=WEDNESDAY)
    assert refusal.value.reason == catalog.MISSING


def test_the_filters_left_out_are_not_checked_for_the_entries_measured(lexicon):
    """B answers as QR2 measured it, also when its call leaves out a name or a date of the question."""
    call = Call("commandes_achat", {"etat": "toutes", "forme": "nombre_commandes"})
    question = "Combien de commandes à Gemini Furniture depuis mars 2026 ?"
    assert catalog.render(call, lexicon, question=question) == catalog.render(call, lexicon)


def test_a_period_is_not_anchored_for_the_entries_measured(lexicon):
    """B answers as QR2 measured it: a period its question does not write is still rendered."""
    call = Call("ventes_total", {"mesure": "montant_ht", "debut": "2026-03-01", "fin": "2026-04-01"})
    question = "Combien avons-nous livré en mars ?"
    assert catalog.render(call, lexicon, question=question) == catalog.render(call, lexicon)


def test_a_call_out_of_the_entries_given_is_unknown(lexicon):
    """Plan CP-01, decision 4: a system renders the entries it offers, and no other."""
    call = Call("bilan_propositions", {})
    measured = {entry.name: entry for entry in catalog.ENTRIES}
    with pytest.raises(CallRefused) as refusal:
        catalog.render(call, lexicon, entries=measured)
    assert refusal.value.reason == catalog.UNKNOWN
    assert catalog.render(call, lexicon) == catalog.render(call, lexicon, entries=catalog.CATALOG)


def test_the_rendering_inserts_only_literals(lexicon):
    sql = catalog.render(
        Call(
            "ventes_total",
            {
                "mesure": "quantite_livree",
                "debut": "2026-03-01",
                "fin": "2026-04-01",
                "articles": ["Chaise de conférence"],
            },
        ),
        lexicon,
    )
    assert "article_id in (2, 3)" in sql  # the article_id as integers, never a name or a reference
    assert "date '2026-03-01'" in sql and "date '2026-04-01'" in sql
    assert "conférence" not in sql.casefold() and "E-COM" not in sql


def test_a_supplier_is_rendered_as_its_resolved_name_escaped():
    lexicon = catalog.Lexicon([], ["L'Atelier d'O'Brien"], [], [])
    sql = catalog.render(
        Call("achats_total", {"mesure": "quantite_commandee", "fournisseur": "L'Atelier"}), lexicon
    )
    assert "'L''Atelier d''O''Brien'" in sql
    sandbox.analyse(sql)


VALID = {"mesure": "quantite_livree", "debut": "2025-01-01", "fin": "2025-02-01", "articles": ["E-COM11"]}


@pytest.mark.parametrize(
    ("call", "reason"),
    [
        (Call("ventes_totales", VALID), catalog.UNKNOWN),
        (Call("ventes_total", {k: v for k, v in VALID.items() if k != "mesure"}), catalog.MISSING),
        (Call("ventes_total", {k: v for k, v in VALID.items() if k != "fin"}), catalog.MISSING),
        (Call("ventes_total", {**VALID, "societe": 1}), catalog.EXTRA),
        (Call("ventes_total", {**VALID, "articles": "E-COM11"}), catalog.TYPE),
        (Call("ventes_total", {**VALID, "articles": [11]}), catalog.TYPE),
        (Call("ventes_total", {**VALID, "mesure": 3}), catalog.TYPE),
        (Call("ventes_total", {**VALID, "debut": 20250101}), catalog.TYPE),
        (Call("ventes_total", {**VALID, "mesure": "volume"}), catalog.CHOICE),
        (Call("ventes_total", {**VALID, "debut": "2025-1-1"}), catalog.DATE),
        (Call("ventes_total", {**VALID, "debut": "01/01/2025"}), catalog.DATE),
        (Call("ventes_total", {**VALID, "debut": "20250101"}), catalog.DATE),
        (Call("ventes_total", {**VALID, "fin": "2025-02-30"}), catalog.DATE),
        (Call("ventes_total", {**VALID, "fin": "2025-01-01"}), catalog.PERIOD),
        (Call("ventes_total", {**VALID, "debut": "2025-03-01"}), catalog.PERIOD),
        (Call("ventes_total", {**VALID, "articles": ["Chaise"]}), catalog.UNRESOLVED),
        (Call("ventes_total", ["quantite_livree"]), catalog.TYPE),
    ],
)
def test_a_call_that_breaks_a_rule_is_refused_with_its_reason(call, reason, lexicon):
    with pytest.raises(CallRefused) as refused:
        catalog.render(call, lexicon)
    assert refused.value.reason == reason


RANKING = {"mesure": "montant_ht", "n": 3, "debut": "2025-01-01", "fin": "2026-01-01"}


@pytest.mark.parametrize(
    ("n", "reason"), [(0, catalog.RANGE), (21, catalog.RANGE), (True, catalog.TYPE), ("3", catalog.TYPE)]
)
def test_n_is_an_integer_from_1_to_20(n, reason, lexicon):
    with pytest.raises(CallRefused) as refused:
        catalog.render(Call("classement_ventes", {**RANKING, "n": n}), lexicon)
    assert refused.value.reason == reason
    for good in (1, 20):
        catalog.render(Call("classement_ventes", {**RANKING, "n": good}), lexicon)


def test_an_unknown_supplier_or_partner_is_unresolved(lexicon):
    with pytest.raises(CallRefused) as refused:
        catalog.render(Call("achats_total", {"mesure": "montant", "fournisseur": "Acme"}), lexicon)
    assert refused.value.reason == catalog.UNRESOLVED
    with pytest.raises(CallRefused) as refused:
        catalog.render(
            Call("commandes_en_cours", {"type": "achat", "forme": "lignes", "partenaire": "Zorglub"}), lexicon
        )
    assert refused.value.reason == catalog.UNRESOLVED


def test_a_period_is_given_whole_or_not_at_all(lexicon):
    with pytest.raises(CallRefused) as refused:
        catalog.render(Call("achats_total", {"mesure": "montant", "debut": "2025-01-01"}), lexicon)
    assert refused.value.reason == catalog.MISSING
    catalog.render(Call("achats_total", {"mesure": "montant"}), lexicon)  # the whole history


def test_an_optional_slot_left_empty_is_absent(lexicon):
    with_null = catalog.render(Call("ventes_total", {**VALID, "articles": None}), lexicon)
    with_empty = catalog.render(Call("ventes_total", {**VALID, "articles": []}), lexicon)
    without = catalog.render(
        Call("ventes_total", {k: v for k, v in VALID.items() if k != "articles"}), lexicon
    )
    assert with_null == with_empty == without
    assert "article_id" not in without


def test_a_comparison_needs_two_articles_at_least(lexicon):
    call = Call(
        "comparaison_ventes",
        {"articles": ["E-COM11"], "mesure": "quantite_livree", "debut": "2025-01-01", "fin": "2026-01-01"},
    )
    with pytest.raises(CallRefused) as refused:
        catalog.render(call, lexicon)
    assert refused.value.reason == catalog.TYPE


def test_every_pair_of_dates_is_checked(lexicon):
    evolution = {
        "mesure": "quantite_livree",
        "sens": "hausse",
        "debut_avant": "2025-01-01",
        "fin_avant": "2025-07-01",
        "debut_apres": "2026-01-01",
        "fin_apres": "2026-07-01",
    }
    catalog.render(Call("evolution_ventes", evolution), lexicon)
    with pytest.raises(CallRefused) as refused:
        catalog.render(Call("evolution_ventes", {**evolution, "fin_apres": "2025-12-01"}), lexicon)
    assert refused.value.reason == catalog.PERIOD


def test_the_anchoring_refuses_an_article_or_supplier_absent_from_the_question(lexicon):
    call = Call("ventes_total", VALID)
    catalog.render(call, lexicon, question="Combien d'armoires avec portes en janvier 2025 ?")
    catalog.render(call, lexicon, question="Combien de E-COM11 en janvier 2025 ?")
    with pytest.raises(CallRefused) as refused:
        catalog.render(call, lexicon, question="Combien de lampes de bureau en janvier 2025 ?")
    assert refused.value.reason == catalog.ANCHOR
    supplier = Call("achats_total", {"mesure": "montant", "fournisseur": "Wood Corner"})
    catalog.render(supplier, lexicon, question="Combien avons-nous acheté chez Wood ?")
    with pytest.raises(CallRefused) as refused:
        catalog.render(supplier, lexicon, question="Combien avons-nous acheté chez Gemini ?")
    assert refused.value.reason == catalog.ANCHOR


def test_a_name_resolves_to_variants_the_question_mentions(lexicon):
    """« Chaise de conférence » for a question on E-COM13 alone would answer for both variants: refused."""
    call = Call("ventes_total", {**VALID, "articles": ["Chaise de conférence"]})
    with pytest.raises(CallRefused) as refused:
        catalog.render(call, lexicon, question="Combien de E-COM13 en janvier 2025 ?")
    assert refused.value.reason == catalog.ANCHOR


# --- Corrections of the code review (step 5.2) ---------------------------------


def test_a_supplier_named_inside_another_is_not_also_mentioned():
    lexicon = catalog.Lexicon([], ["Acme", "Acme Mobilier"], [], [])
    assert lexicon.mentions("Combien chez Acme Mobilier ?").suppliers == ("Acme Mobilier",)
    assert lexicon.mentions("Combien chez Acme ?").suppliers == ("Acme",)


def test_a_reference_given_narrows_the_name_for_the_anchoring(lexicon):
    """« chaises de conférence E-COM13 »: E-COM13 alone is anchored, as A reads it."""
    question = "Combien de chaises de conférence E-COM13 ont été livrées en 2025 ?"
    for articles in (["E-COM12"], ["Chaise de conférence"]):
        with pytest.raises(CallRefused) as refused:
            catalog.render(Call("ventes_total", {**VALID, "articles": articles}), lexicon, question=question)
        assert refused.value.reason == catalog.ANCHOR
    catalog.render(Call("ventes_total", {**VALID, "articles": ["E-COM13"]}), lexicon, question=question)
    both = "Combien de chaises de conférence (E-COM12 et E-COM13) ont été livrées en 2025 ?"
    catalog.render(
        Call("ventes_total", {**VALID, "articles": ["Chaise de conférence"]}), lexicon, question=both
    )
    assert lexicon.mentions(question).anchored_ids == {3}


def test_two_references_starting_at_the_same_place_keep_the_longest():
    lexicon = catalog.Lexicon([(1, "ABC", "Un"), (2, "ABC DEF", "Deux")], [], [], [])
    mentions = lexicon.mentions("Stock de ABC DEF ?")
    assert [mention.ids for mention in mentions.articles if mention.reference] == [frozenset({2})]


def test_a_reference_shared_by_two_articles_designates_both():
    lexicon = catalog.Lexicon([(1, "E-COM11", "Armoire"), (2, "E-COM11", "Armoire")], [], [], [])
    assert lexicon.article("E-COM11") == {1, 2}
    assert lexicon.mentions("Stock de E-COM11 ?").article_ids == {1, 2}


def test_a_truncated_lexicon_is_refused():
    def truncated(sql, companies):
        return sandbox.Result(["a", "b", "c"], [], sql, 0.0, True)

    with pytest.raises(RuntimeError, match="tronqué"):
        catalog.Lexicon.read(truncated)


def test_the_quantity_received_is_counted_on_the_date_of_reception(lexicon):
    sql = catalog.render(
        Call("achats_total", {"mesure": "quantite_recue", "debut": "2025-01-01", "fin": "2026-01-01"}),
        lexicon,
    )
    assert "date_reception >= date '2025-01-01'" in sql and "date_commande" not in sql
    ordered = catalog.render(
        Call("achats_total", {"mesure": "quantite_commandee", "debut": "2025-01-01", "fin": "2026-01-01"}),
        lexicon,
    )
    assert "date_commande >= date '2025-01-01'" in ordered


# --- Tests missing at the review of lot 5 (suite 5), taken up at lot 1 of QR2 ------------


@pytest.mark.parametrize(
    ("pattern", "text", "spans"),
    [
        ("tiroir", "un tiroir noir", [(3, 9)]),
        ("tiroir", "un multitiroir", []),  # a name inside a longer word does not count
        ("tiroir", "un tiroirnoir", []),
        ("tiroir", "un sous-tiroir", []),
        ("e-com1", "stock de e-com11", []),
        ("furn_0269", "furn_02690", []),
        ("gemini", "gemini, puis gemini", [(0, 6), (13, 19)]),
    ],
)
def test_a_mention_is_a_whole_word(pattern, text, spans):
    assert catalog._find(pattern, text) == spans


def test_a_name_inside_a_longer_word_is_no_mention(lexicon):
    assert lexicon.mentions("Combien de multitiroirs en stock ?").articles == ()
    assert lexicon.mentions("Stock de E-COM111 ?").articles == ()


def test_the_anchoring_refuses_a_partner_absent_from_the_question(lexicon):
    call = Call("commandes_en_cours", {"type": "achat", "forme": "lignes", "partenaire": "Lumber Inc"})
    catalog.render(call, lexicon, question="Quelles lignes d'achat sont en cours chez Lumber Inc ?")
    with pytest.raises(CallRefused) as refused:
        catalog.render(call, lexicon, question="Quelles lignes d'achat sont en cours chez Wood Corner ?")
    assert refused.value.reason == catalog.ANCHOR
    with pytest.raises(CallRefused) as refused:
        catalog.render(call, lexicon, question="Quelles lignes d'achat sont en cours ?")
    assert refused.value.reason == catalog.ANCHOR
