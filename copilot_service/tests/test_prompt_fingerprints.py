"""The prompts of the existing systems do not change, byte for byte (plan QR2, lot 2, decision 7).

A, B, C-local, C-local-2, C-API and D keep the code they were measured and chosen with on the development
set. The SHA-256 of each prompt they build, on fixed inputs, was taken on the commit of ``main`` the lot 2
starts from (e68becc); a change of one character changes it.
"""

import hashlib
import json

import pytest
from mizan_text2sql import catalog, function_calling, prompts

QUESTION = "Quel est le stock en main de la chaise de bureau FURN_7777 dans l'entrepôt de Chicago ?"
EXAMPLES = [
    (
        "Combien de lignes d'achat sont en retard ?",
        "select count(*) from v_achats_lignes where retard_jours > 0",
    )
]
VIEWS = ["v_stock_niveau", "v_achats_lignes"]


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def built() -> dict[str, object]:
    """Every prompt of the existing systems, on fixed inputs."""
    base = prompts.build_pipeline_messages(QUESTION, views=VIEWS, examples=EXAMPLES)
    return {
        "squelette-sql": prompts.build_messages(QUESTION, template=prompts.SQL_ONLY),
        "squelette-raisonnement": prompts.build_messages(QUESTION, template=prompts.REASONING),
        "pipeline-sql": base,  # C-local, C-API and C inside D
        "pipeline-raisonnement": prompts.build_pipeline_messages(
            QUESTION, views=VIEWS, examples=EXAMPLES, template=prompts.REASONING
        ),  # C-local-2
        "pipeline-sans-exemples": prompts.build_pipeline_messages(QUESTION, views=VIEWS, examples=[]),
        "correction": prompts.correction_messages(base, faulty_sql="select x", error="colonne x inconnue"),
        "fonctions": function_calling.build_messages(QUESTION),  # B, and B inside D
        "outils": catalog.tool_schemas(),
    }


FINGERPRINTS = {
    "squelette-sql": "51207e33133d737cf9212faad7e846e8110f7772de1bd63d90de5e8e92db7ab1",
    "squelette-raisonnement": "d224d501d5b3361fe83e0a511cbc579ea3f9d590ed5abdb46572ba7101b274e0",
    "pipeline-sql": "e24f618daaeccfa8f4a8ad0b2734039e12790d9ad07f5edb782f02a6c3b2f47a",
    "pipeline-raisonnement": "40b1be05d0c5e62d27df6520756d0920750e9dc41c7e3a7f7e8978867a4ffcb8",
    "pipeline-sans-exemples": "628414087929a8bd4285558f80c4b7f78c87dbb63f12960424d4bfb04c2049f8",
    "correction": "d36a0fbdb64e2f65ab3102767d9bb6bf853da482982171ef6a7c4313e714dd49",
    "fonctions": "5b4336dd0a6ea27a70a3be923350428ace8ef5fa13f37a9020f689348e83d274",
    "outils": "b22a62916f1dbbaa9926a16cc1e2592b7a0978d0fc52273ee4a24d9556f9b934",
}


@pytest.mark.parametrize("name", sorted(FINGERPRINTS))
def test_the_prompt_of_an_existing_system_keeps_its_fingerprint(name):
    assert digest(built()[name]) == FINGERPRINTS[name]
