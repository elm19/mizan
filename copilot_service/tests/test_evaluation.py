"""Evaluation module of the Text-to-SQL copilot: question set, split, comparison, fingerprint, Wilson (CP-05).

Lots 2a, 2b and 4 of plan CP-05, without any base: nothing here reads Odoo or PostgreSQL.
"""

import dataclasses
import hashlib
import json
import math
import time
import unicodedata
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import sqlglot
from mizan_text2sql import evaluation
from mizan_text2sql.evaluation import InvalidQuestion, Question, Table
from mizan_text2sql.sandbox import VIEWS, Refused, Result
from sqlglot import exp

SALES = (
    "select sum(quantite_livree) from v_ventes_jour where reference = 'E-COM11' "
    "and jour >= date '2026-10-01' and jour < date '2026-11-01'"
)


def record(**changes) -> dict:
    """A valid question of level 1, with ``changes``; a value ``...`` removes the key."""
    base = {
        "id": "n1-001",
        "question": "Combien d'unités d'E-COM11 la société 1 a-t-elle livrées en octobre 2026 ?",
        "niveau": 1,
        "societes": [1],
        "sql": SALES,
        "ordre": False,
        "vues": ["v_ventes_jour"],
        "auteur": "executant",
        "note": "",
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not ...}


def unanswerable(**changes) -> dict:
    fields = {
        "id": "sr-001",
        "niveau": "sans-reponse",
        "sql": None,
        "vues": [],
        "note": "factures hors des vues",
        "categorie": "hors-vues",
    }
    return record(**{**fields, **changes})


def question(id: str, level: int | str = 1, author: str = "executant") -> Question:
    """A valid question whose text is its own: a text is never given twice."""
    text = f"Question {id} sur les livraisons d'octobre 2026 ?"
    if level == "sans-reponse":
        return Question.from_record(unanswerable(id=id, auteur=author, question=text))
    return Question.from_record(record(id=id, niveau=level, auteur=author, question=text))


RAW = "select m.product_id from stock_move m order by m.product_id"


def with_raw(question: Question) -> Question:
    """``question`` with a reference on Odoo's tables if it has none: decision 9 asks it of the test file."""
    if not question.answerable or question.raw_sql is not None:
        return question
    return dataclasses.replace(question, raw_sql=RAW)


def check(*questions: Question) -> None:
    """Check questions that ``split`` puts in test, each alone in its stratum, so each with a ``sql_brut``."""
    evaluation.check_questions([], [with_raw(question) for question in questions])


def write(path, records) -> None:
    path.write_bytes("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records).encode())


# Loading


def test_two_files_are_read_into_questions(tmp_path):
    write(tmp_path / "dev.jsonl", [record(sql_brut="select 1 from stock_move"), unanswerable()])
    write(tmp_path / "test.jsonl", [record(id="n1-002", societes=[1, 3], ordre=True)])
    dev = evaluation.load_questions(tmp_path / "dev.jsonl")
    test = evaluation.load_questions(tmp_path / "test.jsonl")
    first, second = dev
    assert (first.id, first.level, first.companies, first.views, first.raw_sql) == (
        "n1-001",
        1,
        (1,),
        ("v_ventes_jour",),
        "select 1 from stock_move",
    )
    assert (second.level, second.sql, second.raw_sql, second.answerable) == (
        "sans-reponse",
        None,
        None,
        False,
    )
    assert (test[0].companies, test[0].ordered, test[0].answerable) == ((1, 3), True, True)


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "n1-1"},
        {"id": "N1-001"},
        {"id": "n4-001"},
        {"id": "n1-0001"},
        {"id": "n2-001"},  # the prefix says level 2, the question level 1
        {"id": "n1-١٢٣"},  # digits, but not ASCII ones
        {"question": ...},
        {"niveau": ...},
        {"societes": ...},
        {"sql": ...},
        {"ordre": ...},
        {"vues": ...},
        {"auteur": ...},
        {"note": ...},
        {"commentaire": "clé inconnue"},
        {"niveau": 0},
        {"niveau": 4},
        {"niveau": "1"},
        {"niveau": True},
        {"sql": None},
        {"sql": " "},
        {"societes": []},
        {"societes": ["1"]},
        {"societes": [1.0]},
        {"societes": [True]},
        {"societes": [0]},
        {"societes": [4]},  # only companies 1, 2 and 3, those of the fingerprint
        {"societes": [1, 4]},
        {"societes": 1},
        {"ordre": "non"},
        {"vues": "v_ventes_jour"},
        {"question": ""},
        {"societes": [1, 1]},  # a company given twice (review of lot 2a)
        {"societes": [3, 1, 3]},
        {"sql_brut": 5},  # not a text, at loading
        {"sql_brut": ["select 1 from stock_move"]},
    ],
)
def test_a_malformed_question_is_refused(changes):
    with pytest.raises(InvalidQuestion):
        Question.from_record(record(**changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"sql": SALES},
        {"sql_brut": "select 1 from stock_move"},
        {"note": ""},
        {"niveau": 1},
        {"id": "n1-001"},
        {"ordre": True},  # no rows to order (review of lot 2a)
    ],
)
def test_a_malformed_question_without_answer_is_refused(changes):
    """No reference for a question without answer, and a note that gives the reason (decision 4)."""
    with pytest.raises(InvalidQuestion):
        Question.from_record(unanswerable(**changes))


def test_a_duplicate_id_or_a_line_not_json_is_refused(tmp_path):
    write(tmp_path / "dev.jsonl", [record(), record()])
    with pytest.raises(InvalidQuestion, match="n1-001"):
        evaluation.load_questions(tmp_path / "dev.jsonl")
    (tmp_path / "test.jsonl").write_bytes(b'{"id": "n1-001"\n')
    with pytest.raises(InvalidQuestion, match="line 1"):
        evaluation.load_questions(tmp_path / "test.jsonl")
    other_text = Question.from_record(record(id="n1-001", question="Autre question ?"))
    with pytest.raises(InvalidQuestion, match="ids given twice.*n1-001"):  # once in each file
        evaluation.check_questions([question("n1-001")], [other_text])


def test_a_key_given_twice_on_a_line_is_refused_with_the_line(tmp_path):
    """Review of lot 2a: json keeps the last value of a key given twice, without a word."""
    twice = json.dumps(record(id="n1-002"))[:-1] + ', "sql": "select 1 as n from v_ventes_jour"}'
    (tmp_path / "dev.jsonl").write_bytes(json.dumps(record()).encode() + b"\n" + twice.encode() + b"\n")
    with pytest.raises(InvalidQuestion, match="line 2.*'sql'.*twice"):
        evaluation.load_questions(tmp_path / "dev.jsonl")


def test_a_line_json_cannot_read_is_refused_with_its_number(tmp_path):
    path = tmp_path / "dev.jsonl"
    for line in ['{"niveau": ' + "9" * 5000 + "}", "[" * 100_000]:  # integer too long, nesting too deep
        path.write_bytes(json.dumps(record()).encode() + b"\n" + line.encode() + b"\n")
        with pytest.raises(InvalidQuestion, match="line 2"):
            evaluation.load_questions(path)


def test_the_same_question_text_twice_is_refused_even_across_the_files():
    first = Question.from_record(record(id="n1-001"))
    spaced = "  " + first.question.replace(" ", "  ").upper()  # spaces and case do not make another text
    again = Question.from_record(record(id="n1-002", question=spaced, societes=[3]))
    with pytest.raises(InvalidQuestion, match="same question text twice: n1-001, n1-002"):
        evaluation.check_questions([first], [with_raw(again)])
    with pytest.raises(InvalidQuestion, match="n1-002"):
        check(first, again)
    decomposed = unicodedata.normalize("NFD", first.question).replace(" ?", "?")  # é as e + accent, no space
    with pytest.raises(InvalidQuestion, match="n1-003"):
        check(first, Question.from_record(record(id="n1-003", question=decomposed)))


def test_a_line_is_cut_on_newlines_only(tmp_path):
    text = "Combien d'unités livrées\u2028en octobre 2026 ?"  # U+2028, written raw by json.dumps
    write(tmp_path / "dev.jsonl", [record(question=text, note="lu\x85tel quel"), record(id="n1-002")])
    first, second = evaluation.load_questions(tmp_path / "dev.jsonl")
    assert (first.question, first.note, second.id) == (text, "lu\x85tel quel", "n1-002")


def test_a_bom_is_accepted_and_a_file_not_in_utf8_refused(tmp_path):
    path = tmp_path / "dev.jsonl"
    valid = json.dumps(record()).encode() + b"\n"
    path.write_bytes(b"\xef\xbb\xbf" + valid)
    assert [q.id for q in evaluation.load_questions(path)] == ["n1-001"]
    in_cp1252 = json.dumps(record(id="n1-002"), ensure_ascii=False).encode("cp1252")
    for bad in [in_cp1252, b"\xe9"]:  # the second right after the newline: the BOM must not shift the line
        for bom in [b"", b"\xef\xbb\xbf"]:
            path.write_bytes(bom + valid + bad + b"\n")
            with pytest.raises(InvalidQuestion, match="line 2.*UTF-8"):
                evaluation.load_questions(path)


# Queries (decision 8)


@pytest.mark.parametrize(
    "dated",
    [
        "current_date",
        "current_timestamp",
        "now()",
        "age(jour)",
        "localtimestamp",
        "date 'today'",
        "'now'::timestamp",
        "cast('yesterday' as date)",
        "'yesterday 00:00'::timestamp",  # composite strings, and the other forms of a string
        "E'today'::date",
        "$$Tomorrow$$::date",
        "U&'now'::timestamp",
        "current_time",  # the synonyms of 13 November, tested since the review of lot 2a
        "transaction_timestamp()",
        "statement_timestamp()",
        "clock_timestamp()",
        "timeofday()",
    ],
)
def test_a_relative_date_is_refused_in_sql_and_in_raw_sql(dated):
    in_sql = record(sql=f"select {dated} as d, quantite_livree from v_ventes_jour")
    with pytest.raises(InvalidQuestion, match="relative"):
        evaluation.check_questions([], [Question.from_record(in_sql)])
    raw = dated.replace("jour", "m.date")
    in_raw = record(sql_brut=f"select {raw} as d, m.quantity_product_uom from stock_move m")
    with pytest.raises(InvalidQuestion, match="relative"):
        evaluation.check_questions([], [Question.from_record(in_raw)])


def test_a_text_that_only_holds_now_or_today_is_not_a_date():
    sql = "select article from v_ventes_jour where article like '%today%' or entrepot = 'Now Furniture'"
    check(Question.from_record(record(sql=sql)))


def test_a_dated_period_and_age_with_two_dates_are_accepted():
    sql = "select article, age(date '2026-10-31', min(jour)) from v_ventes_jour group by article"
    raw = "select m.product_id, age(date '2026-10-31', min(m.date)) from stock_move m group by m.product_id"
    evaluation.check_questions([], [Question.from_record(record(sql=sql, sql_brut=raw))])


@pytest.mark.parametrize(
    ("sql", "views"),
    [
        (SALES, ["v_ventes_jour"]),
        (
            "select article from v_stock_niveau union select article from v_commandes_en_cours",
            ["v_commandes_en_cours", "v_stock_niveau"],
        ),  # fmt: skip
        ("with v as (select article from v_ventes_jour) select article from v", ["v_ventes_jour"]),  # CTE
        (
            "select a.article from v_achats_lignes a join v_achats_lignes b on a.ligne_id = b.ligne_id",
            ["v_achats_lignes"],
        ),  # fmt: skip
    ],
)
def test_the_views_listed_are_the_views_read_by_sql(sql, views):
    check(Question.from_record(record(sql=sql, vues=views)))
    for wrong in [views[:-1], [*views, "v_fournisseurs_perf"], [*views, views[0]]]:
        with pytest.raises(InvalidQuestion, match="vues"):
            evaluation.check_questions([], [Question.from_record(record(sql=sql, vues=wrong))])


def test_a_reference_the_sandbox_refuses_or_that_reads_no_view_is_refused():
    reference = record(sql="select name from purchase_order", vues=[])
    with pytest.raises(InvalidQuestion, match="sandbox"):
        check(Question.from_record(reference))
    with pytest.raises(InvalidQuestion, match="no view"):
        check(Question.from_record(record(sql="select 1 as n", vues=[])))


@pytest.mark.parametrize(
    ("changes", "refused"),
    [
        ({"ordre": True, "sql": "select article from v_ventes_jour"}, True),
        ({"sql": "select article from v_ventes_jour limit 5"}, True),
        ({"sql": "select article from v_ventes_jour order by article offset 2"}, False),
        ({"sql": "select article from v_ventes_jour offset 2"}, True),
        ({"sql": "select article from (select article from v_ventes_jour limit 3) s"}, True),  # anywhere
        ({"sql": "select article from ((select article from v_ventes_jour) limit 3) s"}, True),
        ({"ordre": True, "sql": "select article from v_ventes_jour order by article, jour limit 5"}, False),
        (
            {
                "ordre": True,
                "sql": "select article from v_ventes_jour union select article from v_stock_niveau "
                "order by article",
                "vues": ["v_stock_niveau", "v_ventes_jour"],
            },
            False,
        ),  # fmt: skip
        ({"sql_brut": "select m.product_id from stock_move m limit 3"}, True),
        ({"ordre": True, "sql": SALES + " order by 1", "sql_brut": "select 1 from stock_move"}, True),
    ],
)
def test_ordre_or_a_limit_needs_an_order_by(changes, refused):
    """Decision 8: a limit only after an order by; rows compare in order only if the query sets one."""
    if refused:
        with pytest.raises(InvalidQuestion, match="order by"):
            check(Question.from_record(record(**changes)))
    else:
        check(Question.from_record(record(**changes)))


def test_a_query_nested_too_deeply_is_refused_not_a_crash():
    deep = "(" * 200 + "1" + ")" * 200
    for changes in [{"sql": f"select {deep} as n from v_ventes_jour"}, {"sql_brut": f"select {deep} as n"}]:
        with pytest.raises(InvalidQuestion):
            check(Question.from_record(record(**changes)))


def test_a_raw_reference_made_of_a_comment_alone_is_refused():
    with pytest.raises(InvalidQuestion, match="sql_brut holds 0 statements"):
        check(Question.from_record(record(sql_brut="-- rien à lire")))


@pytest.mark.parametrize(
    ("query", "refused"),
    [
        ("select distinct on (reference) reference, jour from v_ventes_jour", True),
        ("select distinct on (reference) reference, jour from v_ventes_jour order by reference, jour", False),
        (
            "select reference from (select distinct on (reference) reference, jour from v_ventes_jour) s "
            "order by reference",
            True,
        ),  # the order by must be that of the query with the distinct on
        ("select reference, row_number() over (partition by reference) from v_ventes_jour", True),
        ("select reference, ntile(4) over () from v_ventes_jour", True),
        ("select reference, lag(jour) over (partition by reference) from v_ventes_jour", True),
        ("select reference, lead(jour, 2) over () from v_ventes_jour", True),
        ("select reference, first_value(jour) over (partition by reference) from v_ventes_jour", True),
        ("select reference, last_value(jour) over () from v_ventes_jour", True),
        ("select reference, nth_value(jour, 2) over () from v_ventes_jour", True),
        ("select reference, lag(jour) over (partition by reference order by jour) from v_ventes_jour", False),
        ("select reference, sum(quantite_livree) over (partition by reference) from v_ventes_jour", False),
        # Review of part 1: an order by on the keys alone orders nothing, a frame of rows needs an order.
        ("select distinct on (reference) reference, jour from v_ventes_jour order by reference desc", True),
        (
            "select reference, lag(jour) over (partition by reference order by reference) from v_ventes_jour",
            True,
        ),
        ("select reference, first_value(jour) respect nulls over () from v_ventes_jour", True),
        (
            "select reference, sum(quantite_livree) over (rows between 1 preceding and current row) "
            "from v_ventes_jour",
            True,
        ),
        (
            "select reference, sum(quantite_livree) over (partition by reference order by reference "
            "groups between 1 preceding and current row) from v_ventes_jour",
            True,
        ),
        (
            "select reference, sum(quantite_livree) over (order by jour "
            "range between unbounded preceding and current row) from v_ventes_jour",
            False,
        ),  # a range takes the rows of equal jour together
    ],
)
def test_a_distinct_on_or_a_window_without_an_order_is_refused_in_sql_and_in_raw_sql(query, refused):
    """Review of lot 2a: either picks rows in an order PostgreSQL does not fix."""
    raw = (
        query.replace("v_ventes_jour", "stock_move")
        .replace("reference", "product_id")
        .replace("jour", "date")
    )
    raw = raw.replace("quantite_livree", "product_uom_qty")
    for question in [record(sql=query), record(sql_brut=raw)]:
        if refused:
            with pytest.raises(InvalidQuestion, match="order by"):
                check(Question.from_record(question))
        else:
            check(Question.from_record(question))


@pytest.mark.parametrize(
    ("raw", "refused"),
    [
        ("select m.product_id from stock_move m join public.product_product p on p.id = m.product_id", False),
        ("with q as (select product_id from stock_quant) select product_id from q", False),  # its own CTE
        (
            "select date_trunc('month', m.date)::date, round(sum(m.product_qty)::numeric, 2), "
            "coalesce(max(o.name), '') from stock_move m "
            "left join sale_order_line l on l.id = m.sale_line_id "
            "left join sale_order o on o.id = l.order_id where m.state = 'done' group by 1 order by 1",
            False,
        ),  # functions and casts of the sandbox
        ("select id from account_move", True),  # out of the perimeter of decision 9
        ("select relname from pg_catalog.pg_class", True),
        ("select usename from pg_user", True),
        ("select id from odoo.stock_move", True),
        ("select id from pg_catalog.stock_move", True),  # a table of the perimeter, in another schema
        ("with q as (select 1 as id) select id from q join other_table t using (id)", True),
        ("copy (select 1) to program 'id'", True),  # one SELECT or a union, nothing else
        ("delete from stock_move", True),
        ("show search_path", True),
        ("select 1 from stock_move for update", True),
        ("select * into copie from stock_move", True),
        ("with recursive r(n) as (select 1 union all select n + 1 from r) select n from r", True),
        ("select pg_read_file('/etc/passwd')", True),  # functions and casts out of the whitelist
        ("select lo_import('/etc/passwd') from stock_move", True),
        ("select pg_sleep(10) from stock_move", True),
        ("select m.id::regclass from stock_move m", True),
        ("select name from res_partner where name similar to 'a%'", True),
        # Review of part 1: names folded as PostgreSQL does, the size rules of the sandbox, a whole row.
        ('with "ACCOUNT_MOVE" as (select 1 as id) select id from ACCOUNT_MOVE', True),  # reads account_move
        ('with "RES_USERS" as (select 1 as password) select password from RES_USERS', True),
        ("select id from Stock_Move", False),
        ("select id from PUBLIC.stock_move", False),
        ("select id from stock_move cross join rows from (generate_series(1, 2)) g", True),
        ("select m from stock_move m", True),
        (
            "with "
            + ", ".join(f"c{k} as (select id from stock_move)" for k in range(11))
            + " select id from c0",
            True,
        ),
        ("select " + " || ".join(["name"] * 12) + " from res_partner", True),
        ("select name from res_partner where name = '" + "x" * 10_000 + "'", True),
    ],
)
def test_a_raw_reference_is_one_select_on_the_perimeter_with_the_functions_of_the_sandbox(raw, refused):
    """Decision 9 and review of lot 2a: the verifier runs sql_brut as the superuser, after this check only."""
    if refused:
        with pytest.raises(InvalidQuestion, match="sql_brut refused"):
            check(Question.from_record(record(sql_brut=raw)))
    else:
        check(Question.from_record(record(sql_brut=raw)))


def test_the_raw_reference_run_is_the_sql_regenerated_from_the_tree_checked():
    """Review of part 1: as in the sandbox, the verifier runs what was checked, never the text received."""
    raw = "select m.product_id -- l'article\nfrom Stock_Move m where m.state = 'done' order by 1"
    executed = evaluation.raw_query(raw)
    assert executed == (
        'SELECT "m"."product_id" FROM "public"."stock_move" AS "m" WHERE "m"."state" = \'done\' ORDER BY 1'
    )
    with pytest.raises(Refused):
        evaluation.raw_query("select id from account_move")


def test_a_sample_of_rows_is_refused_in_sql_and_in_raw_sql():
    """Review of part 1: tablesample draws other rows at each run."""
    for changes in [
        {"sql": "select reference from v_ventes_jour tablesample system (10)"},
        {"sql_brut": "select product_id from stock_move tablesample bernoulli (10)"},
    ]:
        with pytest.raises(InvalidQuestion, match="tablesample"):
            check(Question.from_record(record(**changes)))


def test_the_first_17_test_questions_of_each_level_by_sha256_carry_a_raw_reference():
    everyone = [question(f"n1-{k:03}") for k in range(1, 31)] + [
        question(f"n2-{k:03}", 2) for k in range(1, 5)
    ]
    dev, test = evaluation.split(everyone)  # level 1: 10 and 20; level 2: 1 and 3

    def first(level: int) -> list[Question]:
        members = [q for q in test if q.level == level]
        return sorted(members, key=lambda q: hashlib.sha256(q.id.encode()).hexdigest())[:17]

    chosen = {q.id for q in [*first(1), *first(2)]}
    assert len(chosen) == 17 + 3
    carried = [with_raw(q) if q.id in chosen else q for q in test]
    evaluation.check_questions(dev, carried)  # neither development nor the 3 last of level 1 need one
    for missing in [first(1)[-1].id, first(2)[0].id]:
        without = [dataclasses.replace(q, raw_sql=None) if q.id == missing else q for q in carried]
        with pytest.raises(InvalidQuestion, match=f"decision 9.*{missing}"):
            evaluation.check_questions(dev, without)


# Split (decision 7)


def test_the_split_puts_the_first_third_of_each_stratum_by_sha256_in_development():
    strata = {  # level, group of authors: stratum sizes 5, 4, 2, 1, 2, 3, the team mixing executant and marc
        (1, "equipe"): [question(f"n1-{k:03}", 1, ("executant", "marc")[k % 2]) for k in range(1, 6)],
        (1, "tiers"): [question(f"n1-{k:03}", 1, f"tiers-{k:02}") for k in range(6, 10)],
        (1, "modele"): [question(f"n1-{k:03}", 1, f"modele-{k:02}") for k in range(10, 12)],
        (2, "equipe"): [question("n2-001", 2)],
        ("sans-reponse", "equipe"): [question(f"sr-{k:03}", "sans-reponse") for k in range(1, 3)],
        (3, "tiers"): [question(f"n3-{k:03}", 3, "tiers-01") for k in range(1, 4)],
    }
    expected_dev = set()
    for members in strata.values():
        ordered = sorted(members, key=lambda q: hashlib.sha256(q.id.encode()).hexdigest())
        expected_dev |= {q.id for q in ordered[: round(len(members) / 3)]}  # n/3 is never a tie
    assert [round(n / 3) for n in (5, 4, 2, 1, 2, 3)] == [2, 1, 1, 0, 1, 1]
    everyone = [q for members in strata.values() for q in members]
    assert {(q.level, q.group) for q in everyone} == strata.keys()
    dev, test = evaluation.split(reversed(everyone))  # the order given does not matter
    assert {q.id for q in dev} == expected_dev and len(dev) == 6
    assert {q.id for q in test} == {q.id for q in everyone} - expected_dev
    evaluation.check_questions(dev, [with_raw(q) for q in test])


def test_a_question_in_the_wrong_file_is_refused():
    dev, test = evaluation.split([with_raw(question(f"n1-{k:03}")) for k in range(1, 7)])
    with pytest.raises(InvalidQuestion, match=rf"wrong file.*to test \['{test[0].id}'\]"):
        evaluation.check_questions([*dev, test[0]], test[1:])
    with pytest.raises(InvalidQuestion, match=rf"wrong file.*to dev \['{dev[0].id}'\]"):
        evaluation.check_questions(dev[1:], [dev[0], *test])


# Authors (decisions 5 and 7, author modele-NN added on 13 November 2026)


@pytest.mark.parametrize(
    "author",
    [
        "Marc",
        "tiers-7",
        "tiers-007",
        "tiers_07",
        "tiers-٠٧",
        "claude",
        "",
        "modele-1",
        "modèle-01",
        "modele-٠١",
    ],
)
def test_the_authors_are_executant_marc_tiers_nn_or_modele_nn(author):
    with pytest.raises(InvalidQuestion):
        Question.from_record(record(auteur=author))


def test_the_share_of_third_parties_counts_tiers_nn_only():
    authors = ["tiers-01", "tiers-12", "marc", "executant", "executant", "modele-01"]
    questions = [question(f"n1-{k:03}", author=author) for k, author in enumerate(authors, start=1)]
    assert [q.group for q in questions] == ["tiers", "tiers", "equipe", "equipe", "equipe", "modele"]
    assert evaluation.third_party_share(questions) == pytest.approx(2 / 6)


# Category and sources (lot 4, amendment of 17 November 2026, points 2 and 5)


@pytest.mark.parametrize("category", ["hors-domaine", "hors-vues"])
def test_a_question_without_answer_carries_its_category(category):
    assert Question.from_record(unanswerable(categorie=category)).category == category


@pytest.mark.parametrize("category", [..., None, "", "hors domaine", "Hors-vues", "autre", ["hors-vues"]])
def test_a_question_without_answer_needs_one_of_the_two_categories(category):
    with pytest.raises(InvalidQuestion, match="categorie"):
        Question.from_record(unanswerable(categorie=category))


@pytest.mark.parametrize("category", ["hors-vues", "hors-domaine", None])
def test_a_question_with_an_answer_has_no_category(category):
    """Forbidden, even null: a key set on a question with an answer is a mistake of the writer."""
    with pytest.raises(InvalidQuestion, match="categorie"):
        Question.from_record(record(categorie=category))
    assert Question.from_record(record()).category is None


def lines(*rows: str) -> bytes:
    """A file of lines ended by LF, in UTF-8 without BOM, as the amendment asks for the sources."""
    return "".join(f"{row}\n" for row in rows).encode()


def test_a_source_is_read_as_codes_and_questions_kept_word_for_word(tmp_path):
    path = tmp_path / "tiers.txt"
    path.write_bytes(lines("tiers-01\tCombien d’armoires  ?", "tiers-10\tQuel fournisseur ? "))
    assert evaluation.load_source(path, "tiers") == [
        ("tiers-01", "Combien d’armoires  ?"),  # typographic apostrophe and spaces kept
        ("tiers-10", "Quel fournisseur ? "),
    ]
    path.write_bytes(lines("modele-07\tQuel article ?"))
    assert evaluation.load_source(path, "modele") == [("modele-07", "Quel article ?")]
    path.write_bytes(b"")
    assert evaluation.load_source(path, "tiers") == []


@pytest.mark.parametrize(
    ("content", "where"),
    [
        (b"\xef\xbb\xbf" + lines("tiers-01\tQ ?"), "BOM"),
        (b"tiers-01\tQ ?\r\n", "line 1"),  # LF only
        (b"tiers-01\tQ ?", "line 1"),  # the last line ends with LF too
        (lines("tiers-01\tQ ?", "", "tiers-02\tR ?"), "line 2"),  # no empty line
        (lines("tiers-01\tQ ?", "tiers-02 R ?"), "line 2"),  # code<TAB>question
        (lines("tiers-01\tQ ?\tx"), "line 1"),
        (lines("tiers-01\t "), "line 1"),
        (lines("modele-01\tQ ?"), "line 1"),  # a code of the other source
        (lines("tiers-1\tQ ?"), "line 1"),
        (lines("Tiers-01\tQ ?"), "line 1"),
        (lines("tiers-٠١\tQ ?"), "line 1"),
        (lines("tiers-01\tQ ?", "tiers-01\tQ ?"), "line 2"),  # a line given twice
        (lines("tiers-01\tQ ?") + b"tiers-02\tR \xe9 ?\n", "line 2"),  # not UTF-8
    ],
)
def test_a_malformed_source_is_refused_with_its_line(tmp_path, content, where):
    path = tmp_path / "tiers.txt"
    path.write_bytes(content)
    with pytest.raises(InvalidQuestion, match=f"tiers.txt.*{where}"):
        evaluation.load_source(path, "tiers")


def test_the_discarded_lines_are_code_question_and_reason(tmp_path):
    path = tmp_path / "ecartees.tsv"
    path.write_bytes(lines("tiers-01\tCe trimestre ?\tpériode relative", "modele-02\tQ ?\tr"))
    assert evaluation.load_discarded(path) == [
        ("tiers-01", "Ce trimestre ?", "période relative"),
        ("modele-02", "Q ?", "r"),
    ]
    for content in [
        lines("tiers-01\tCe trimestre ?"),  # no reason
        lines("tiers-01\tCe trimestre ?\t "),
        lines("tiers-01\tCe trimestre ?\tr\tx"),
        lines("executant\tQ ?\tr"),  # only the lines of the two sources are discarded
        b"\xef\xbb\xbf" + lines("tiers-01\tQ ?\tr"),
        b"tiers-01\tQ ?\tr\r\n",
    ]:
        path.write_bytes(content)
        with pytest.raises(InvalidQuestion, match="ecartees.tsv"):
            evaluation.load_discarded(path)


SOURCES = [
    ("tiers-01", "Combien d’armoires ?"),
    ("tiers-02", "Quel fournisseur ce trimestre ?"),
    ("modele-01", "Quel article ?"),
]
DISCARDED = [("tiers-02", "Quel fournisseur ce trimestre ?", "période relative")]


def placed(id: str, author: str, text: str) -> Question:
    return Question.from_record(record(id=id, auteur=author, question=text))


def test_each_line_of_the_sources_is_placed_or_discarded():
    questions = [
        placed("n1-001", "tiers-01", "Combien d’armoires ?"),
        placed("n1-002", "modele-01", "Quel article ?"),
        question("n1-003"),  # the team writes from no source
    ]
    evaluation.check_sources(questions, SOURCES, DISCARDED)
    with pytest.raises(InvalidQuestion, match="neither placed nor discarded.*tiers-02"):
        evaluation.check_sources(questions, SOURCES, [])
    with pytest.raises(InvalidQuestion, match="neither placed nor discarded.*modele-01"):
        evaluation.check_sources(questions[:1], SOURCES, DISCARDED)


def test_a_line_is_never_both_placed_and_discarded():
    questions = [
        placed("n1-001", "tiers-01", "Combien d’armoires ?"),
        placed("n1-002", "modele-01", "Quel article ?"),
    ]
    both = [*DISCARDED, ("tiers-01", "Combien d’armoires ?", "doublon")]
    with pytest.raises(InvalidQuestion, match="placed and discarded.*n1-001"):
        evaluation.check_sources(questions, SOURCES, both)
    twice = [*DISCARDED, DISCARDED[0]]
    with pytest.raises(InvalidQuestion, match="discarded twice.*tiers-02"):
        evaluation.check_sources(questions, SOURCES, twice)
    stray = [*DISCARDED, ("tiers-03", "Autre question ?", "r")]
    with pytest.raises(InvalidQuestion, match="not a line of the sources.*tiers-03"):
        evaluation.check_sources(questions, SOURCES, stray)


@pytest.mark.parametrize(
    ("author", "text"),
    [
        ("tiers-01", "Combien d'armoires ?"),  # a straight apostrophe for the typographic one
        ("tiers-01", "Combien d’armoires  ?"),
        ("tiers-01", "combien d’armoires ?"),
        ("modele-01", "Combien d’armoires ?"),  # the text of a line, under another code
        ("tiers-03", "Combien d’armoires ?"),
    ],
)
def test_a_question_of_a_third_party_or_a_model_is_word_for_word_a_line_under_its_code(author, text):
    questions = [placed("n1-001", author, text), placed("n1-002", "modele-01", "Quel article ?")]
    with pytest.raises(InvalidQuestion, match="word for word.*n1-001"):
        evaluation.check_sources(questions, SOURCES, DISCARDED)


def test_a_line_placed_twice_is_refused_by_check_sources_alone():
    """Review of lot 4, follow-up 5: without check_questions, which refuses a text given twice first."""
    questions = [
        placed("n1-001", "tiers-01", "Combien d’armoires ?"),
        placed("n1-003", "tiers-01", "Combien d’armoires ?"),
        placed("n1-002", "modele-01", "Quel article ?"),
    ]
    with pytest.raises(InvalidQuestion, match="placed twice: n1-001, n1-003"):
        evaluation.check_sources(questions, SOURCES, DISCARDED)


def test_a_missing_source_or_discarded_file_is_refused_with_its_name(tmp_path):
    """Review of lot 4: not a raw FileNotFoundError, which the scripts do not turn into a message."""
    with pytest.raises(InvalidQuestion, match="tiers.txt.*missing"):
        evaluation.load_source(tmp_path / "tiers.txt", "tiers")
    with pytest.raises(InvalidQuestion, match="ecartees.tsv.*missing"):
        evaluation.load_discarded(tmp_path / "ecartees.tsv")


# A reference of level 2 or 3 with an ordered window or an inner limit (amendment, point 6)

RANKED = (
    "select reference, sum(quantite_livree) over (order by jour, reference) as cumul from v_ventes_jour "
    "where jour = date '2026-10-01'"
)
INNER_LIMIT = (
    "select reference from (select reference, sum(quantite_livree) as q from v_ventes_jour "
    "group by reference order by q desc limit 3) s"
)
INNER_OFFSET = (  # review of lot 4, follow-up 5: an offset alone, without any limit
    "select reference from (select reference, sum(quantite_livree) as q from v_ventes_jour "
    "group by reference order by q desc offset 3) s"
)


@pytest.mark.parametrize("level", [2, 3])
@pytest.mark.parametrize(
    "changes",
    [
        {"sql": RANKED},
        {"sql": INNER_LIMIT},
        {"sql": INNER_OFFSET},
        {"sql_brut": "select p from (select m.product_id as p from stock_move m order by m.id limit 3) s"},
        {"sql_brut": "select m.product_id, row_number() over (order by m.id) from stock_move m"},
    ],
)
def test_an_ordered_window_or_an_inner_limit_needs_a_note_on_unique_keys(level, changes):
    """Its keys may tie inside the query, where the verifier does not look: the note says why they cannot."""
    base = {"id": f"n{level}-001", "niveau": level, **changes}
    with pytest.raises(InvalidQuestion, match=f"n{level}-001.*unique"):
        check(Question.from_record(record(**base, note="Classement des références.")))
    check(Question.from_record(record(**base, note="Clés uniques : une ligne par jour et référence.")))


def test_the_word_unique_counts_whatever_its_case():
    """Review of lot 4, follow-up 5: « Unique », capital first, at the start of a sentence."""
    base = {"id": "n2-001", "niveau": 2, "sql": RANKED}
    check(Question.from_record(record(**base, note="Unique : une ligne par jour et référence.")))
    check(Question.from_record(record(**base, note="CLÉS UNIQUES PAR JOUR.")))


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "n1-001", "niveau": 1, "sql": INNER_LIMIT},  # level 1 is not concerned
        {"id": "n2-001", "niveau": 2, "sql": SALES + " order by 1 limit 1"},  # a final limit: the verifier
        {"id": "n2-001", "niveau": 2, "sql": "select sum(quantite_livree) over () from v_ventes_jour"},
    ],
)
def test_a_final_limit_a_window_without_order_or_level_1_need_no_such_note(changes):
    check(Question.from_record(record(**changes)))


# Comparison (decision 10)


def table(*rows, columns=None) -> Table:
    width = len(rows[0]) if rows else 0
    return Table(columns or [f"c{k}" for k in range(width)], list(rows))


def test_values_are_normalized_as_decision_10_says():
    assert evaluation.normalize(Decimal("1.23456749")) == 1.234567
    assert evaluation.normalize(7) == 7.0 and isinstance(evaluation.normalize(7), float)
    assert math.copysign(1, evaluation.normalize(Decimal("-0.0000001"))) == 1  # -0 is 0
    assert math.copysign(1, evaluation.normalize(-0.0)) == 1
    assert evaluation.normalize(date(2026, 3, 1)) == "2026-03-01"
    assert evaluation.normalize(datetime(2026, 3, 1, 8, 30)) == "2026-03-01 08:30:00"
    assert evaluation.normalize(True) is True
    assert evaluation.normalize("Bureau ") == "Bureau "
    assert evaluation.normalize(None) is None


def test_a_timestamp_is_its_date_at_midnight_and_its_postgresql_text_otherwise():
    # Decision 10, completed on 13 November 2026: a space, the fraction without its trailing zeros.
    assert evaluation.normalize(datetime(2026, 3, 1)) == "2026-03-01"
    assert evaluation.normalize(datetime(2026, 3, 1, 0, 0, 1)) == "2026-03-01 00:00:01"
    assert evaluation.normalize(datetime(2026, 3, 1, 0, 0, 0, 1)) == "2026-03-01 00:00:00.000001"
    assert evaluation.normalize(datetime(2026, 3, 1, 8, 30, 0, 500000)) == "2026-03-01 08:30:00.5"
    assert evaluation.normalize(datetime(2026, 3, 1, 8, 30, 0, 120000)) == "2026-03-01 08:30:00.12"
    assert evaluation.normalize(datetime(2026, 3, 1, 8, 30, 0, 123456)) == "2026-03-01 08:30:00.123456"


def test_a_timestamp_with_a_time_zone_keeps_the_wall_clock_time_of_the_session():
    plus_one = timezone(timedelta(hours=1))  # the offset goes, without any conversion
    assert evaluation.normalize(datetime(2026, 3, 1, 8, 30, tzinfo=plus_one)) == "2026-03-01 08:30:00"
    # Midnight at +01:00 stays 1 March, never 28 February at 23:00.
    assert evaluation.normalize(datetime(2026, 3, 1, tzinfo=plus_one)) == "2026-03-01"
    utc = datetime(2026, 3, 1, 8, 30, 0, 500000, tzinfo=UTC)
    assert evaluation.normalize(utc) == "2026-03-01 08:30:00.5"


def test_a_date_equals_its_iso_text_and_a_timestamp_its_postgresql_text():
    minus_five = timezone(timedelta(hours=-5))
    same = [
        (date(2026, 3, 1), "2026-03-01"),
        (datetime(2026, 3, 1), date(2026, 3, 1)),
        (datetime(2026, 3, 1), "2026-03-01"),
        (datetime(2026, 3, 1, 8, 30, 0, 500000), "2026-03-01 08:30:00.5"),
        (datetime(2026, 3, 1, 8, 30, tzinfo=minus_five), datetime(2026, 3, 1, 8, 30)),
    ]
    different = [
        (datetime(2026, 3, 1, 8, 30), "2026-03-01T08:30:00"),
        (datetime(2026, 3, 1, 8, 30, 0, 500000), "2026-03-01 08:30:00.500000"),
        (datetime(2026, 3, 1, 13, 30), datetime(2026, 3, 1, 8, 30, tzinfo=minus_five)),  # same instant
    ]
    for left, right in same:
        assert evaluation.same_result(table((left,)), table((right,)), ordered=False), (left, right)
    for left, right in different:
        assert not evaluation.same_result(table((left,)), table((right,)), ordered=False), (left, right)


def test_the_order_of_the_rows_counts_only_when_the_question_asks_for_one():
    expected, reversed_rows = table(("a", 1), ("b", 2)), table(("b", 2), ("a", 1))
    assert evaluation.same_result(expected, reversed_rows, ordered=False)
    assert not evaluation.same_result(expected, reversed_rows, ordered=True)
    assert evaluation.same_result(expected, table(("a", 1), ("b", 2)), ordered=True)


def test_columns_may_be_permuted_but_not_added_or_removed():
    expected = table(("a", 1), ("b", 2), columns=["article", "quantite"])
    swapped = table((1, "a"), (2, "b"), columns=["n", "nom"])  # the names are ignored
    assert evaluation.same_result(expected, swapped, ordered=True)
    assert not evaluation.same_result(expected, table(("a", 1, 0), ("b", 2, 0)), ordered=False)
    assert not evaluation.same_result(expected, table(("a",), ("b",)), ordered=False)
    # Each column alone holds the same values, but the rows pair them differently.
    assert not evaluation.same_result(table((1, 1), (2, 2)), table((1, 2), (2, 1)), ordered=False)


def test_rows_form_a_multiset():
    expected = table((1,), (1,), (2,))
    assert evaluation.same_result(expected, table((2,), (1,), (1,)), ordered=False)
    assert not evaluation.same_result(expected, table((1,), (2,), (2,)), ordered=False)
    assert not evaluation.same_result(expected, table((1,), (2,)), ordered=False)


def test_numbers_dates_texts_booleans_and_null_compare_after_normalization():
    same = [
        (Decimal("0.12345601"), 0.12345649),  # both 0.123456
        (Decimal("2"), 2),
        (2.0, 2),
        (Decimal("-0.0000001"), 0),
        (date(2026, 3, 1), "2026-03-01"),
        (None, None),
        (True, True),
    ]
    different = [
        (0.123456, 0.123457),
        (None, 0),
        (None, ""),
        (True, 1),  # a boolean is not a number
        ("Bureau", "bureau"),
        ("x", " x"),
        (date(2026, 3, 1), "01/03/2026"),
    ]
    for left, right in same:
        assert evaluation.same_result(table((left,)), table((right,)), ordered=False), (left, right)
    for left, right in different:
        assert not evaluation.same_result(table((left,)), table((right,)), ordered=False), (left, right)


def test_a_decimal_nan_equals_a_float_nan():
    """Review of lot 2b: NaN equals itself in a comparison, whatever its type."""
    assert evaluation.same_result(table((Decimal("NaN"),)), table((float("nan"),)), ordered=True)
    assert not evaluation.same_result(table((Decimal("NaN"),)), table((0.0,)), ordered=True)


def test_an_empty_result_needs_the_same_number_of_columns_and_a_truncated_one_is_wrong():
    assert evaluation.same_result(Table(["a", "b"], []), Table(["x", "y"], []), ordered=False)
    assert not evaluation.same_result(Table(["a", "b"], []), Table(["x"], []), ordered=False)
    rows = [(k,) for k in range(3)]
    truncated = Result(["n"], rows, "select 1", 0.1, True)  # the sandbox read more than 1 000 rows
    assert not evaluation.same_result(Table(["n"], rows), truncated, ordered=False)
    assert evaluation.same_result(
        Table(["n"], rows), Result(["n"], rows, "select 1", 0.1, False), ordered=False
    )
    assert not evaluation.same_result_lenient(Table(["n"], rows), truncated, ordered=False)
    # A truncated expected result is wrong too: the verifier compares the result of sql_brut to that of sql.
    assert not evaluation.same_result(truncated, Table(["n"], rows), ordered=False)
    assert not evaluation.same_result_lenient(truncated, Table(["n"], rows), ordered=False)


def test_columns_with_the_same_values_do_not_make_the_comparison_slow():
    def indicators(width: int, last: int) -> Table:
        """Column k holds a single 1, on row k, then a constant column: every prefix of columns matches."""
        return table(*[(*(int(r == k) for k in range(width)), last) for r in range(40)])

    start = time.perf_counter()
    assert not evaluation.same_result(indicators(8, 5), indicators(8, 6), ordered=False)
    assert not evaluation.same_result_lenient(indicators(5, 5), indicators(11, 6), ordered=False)
    assert time.perf_counter() - start < 1  # 12 s and 22 s with a search that tries every permutation


def test_the_lenient_comparison_accepts_columns_added_to_those_of_the_reference():
    expected = table(("a", 1), ("b", 2))
    wider = table((10, 1, "a"), (20, 2, "b"))
    assert not evaluation.same_result(expected, wider, ordered=False)
    assert evaluation.same_result_lenient(expected, wider, ordered=True)
    assert evaluation.same_result_lenient(expected, expected, ordered=True)
    assert not evaluation.same_result_lenient(expected, table((10, 1, "a")), ordered=False)  # a row missing
    assert not evaluation.same_result_lenient(expected, table((1,), (2,)), ordered=False)  # a column missing
    assert not evaluation.same_result_lenient(expected, table((20, 2, "b"), (10, 1, "a")), ordered=True)


# Fingerprint (decision 1)


def test_the_fingerprint_reads_the_five_views_for_companies_1_2_and_3_read_only():
    script = evaluation.fingerprint_sql()
    statements = [part.strip() for part in script.split(";") if part.strip()]
    assert statements[0] == "begin read only" and statements[-1] == "rollback"
    assert statements[
        1:-2
    ] == [  # the settings that shape the text of a row, fixed so that two sessions agree
        "set local mizan.company_ids = '1,2,3'",
        "set local timezone = 'UTC'",
        "set local datestyle = 'ISO, YMD'",
        "set local intervalstyle = 'postgres'",
        "set local extra_float_digits = 1",
        "set local search_path = public",  # lot 4: pg_get_viewdef qualifies what the path does not reach
        "set local quote_all_identifiers = off",  # and quotes every name if this is on (review of lot 4)
    ]
    (select,) = [sqlglot.parse_one(s, read="postgres") for s in statements if s.startswith("select")]
    tables = {(t.db, t.name) for t in select.find_all(exp.Table)}
    assert tables == {("mizan_analytics", view) for view in VIEWS}
    keys = [node.this for node in select.expressions[0].expressions[::2]]
    assert keys == list(VIEWS)  # one entry per view, in the order of sandbox.VIEWS
    for view, entry in zip(VIEWS, select.expressions[0].expressions[1::2], strict=True):
        assert entry.sql("postgres") == (  # its rows, the md5 of their texts in bytewise order...
            "(SELECT JSONB_BUILD_ARRAY(COUNT(*), MD5(COALESCE(STRING_AGG(CAST(t AS TEXT), CHR(10) "
            "ORDER BY CAST(t AS TEXT) COLLATE \"C\"), '')), "
            # ... and, since lot 4 (review of lot 3, follow-up 2), the md5 of its installed definition
            f"MD5(PG_GET_VIEWDEF(CAST('mizan_analytics.{view}' AS REGCLASS)))) "
            f"FROM mizan_analytics.{view} AS t)"
        )


def test_a_change_of_the_definition_alone_of_a_view_is_seen():
    """Lot 4: a filter by company changed in the base, its rows unchanged, moves the fingerprint."""
    first = {view: [10, f"md5-{view}", f"def-{view}"] for view in VIEWS}
    redefined = {**first, "v_commandes_en_cours": [10, "md5-v_commandes_en_cours", "autre"]}
    assert evaluation.fingerprint_differences(first, redefined) == ["v_commandes_en_cours"]


def test_two_fingerprints_differ_by_the_views_whose_rows_changed():
    first = {view: [10, f"md5-{view}"] for view in VIEWS}
    assert evaluation.fingerprint_differences(first, dict(first)) == []
    changed = {**first, "v_commandes_en_cours": [10, "autre"], "v_stock_niveau": [11, "md5-v_stock_niveau"]}
    assert evaluation.fingerprint_differences(first, changed) == ["v_stock_niveau", "v_commandes_en_cours"]
    missing = {view: value for view, value in first.items() if view != "v_ventes_jour"}
    assert evaluation.fingerprint_differences(first, missing) == ["v_ventes_jour"]
    # A view missing from both pins nothing: it differs too.
    assert evaluation.fingerprint_differences(missing, dict(missing)) == ["v_ventes_jour"]
    assert evaluation.fingerprint_differences({}, {}) == list(VIEWS)


# Wilson (decision 11)


@pytest.mark.parametrize(
    ("successes", "n", "low", "high"),
    [
        # Newcombe (1998), Statistics in Medicine 17, table I, method 3 (score interval without correction)
        (81, 263, 0.2553, 0.3662),
        (15, 148, 0.0624, 0.1605),
        (0, 20, 0.0, 0.1611),
        (1, 29, 0.0061, 0.1718),
        # Closed forms: 0 of n gives [0, z²/(n + z²)], n of n gives [n/(n + z²), 1]
        (0, 10, 0.0, 1.959964**2 / (10 + 1.959964**2)),
        (10, 10, 10 / (10 + 1.959964**2), 1.0),
        (50, 100, 0.4038, 0.5962),  # symmetric around 0.5
    ],
)
def test_the_wilson_interval_matches_published_and_closed_form_values(successes, n, low, high):
    assert evaluation.wilson(successes, n) == pytest.approx((low, high), abs=5e-5)


def test_the_wilson_interval_reaches_0_and_1_exactly():
    for n in range(1, 400):
        assert evaluation.wilson(0, n)[0] == 0.0, n
        assert evaluation.wilson(n, n)[1] == 1.0, n


def test_the_wilson_interval_refuses_an_empty_sample():
    with pytest.raises(ValueError):
        evaluation.wilson(0, 0)
    with pytest.raises(ValueError):
        evaluation.wilson(3, 2)
