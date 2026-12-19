-- Registre du service du copilote (plan HITL-02-CP-06, lot 3, décision 12 ; HITL-02).
--
-- Base à part, dans le conteneur copilot-registry, possédée par le rôle mizan_registre. Appliquée par le service
-- à son démarrage (mizan_text2sql/service/registry.py), dans une transaction, puis notée dans schema_version.
-- Aucune ligne de résultat n'est gardée : seulement leur nombre.

create table query_log (
    id uuid primary key,
    created_at timestamptz not null default now(),
    user_login text not null,
    company_ids integer[] not null,
    question text not null,
    preset_id text,
    proposal_id integer,
    engine text not null,
    model text,
    views text[] not null default '{}',
    sql text,
    majority_sql text,
    confidence double precision check (confidence between 0 and 1),
    abstained boolean,
    row_count integer check (row_count >= 0),
    latency_s double precision not null check (latency_s >= 0),
    code_commit text not null,
    error text,
    -- une réponse a une confiance et dit si elle s'abstient ; une erreur n'a ni l'une ni l'autre
    check ((error is null) = (confidence is not null and abstained is not null))
);

comment on table query_log is
    'Chaque réponse de /v1/ask : question, vues, requête exécutée, confiance, abstention, nombre de lignes, '
    'latence, modèle, utilisateur, sociétés, horodatage (HITL-02). Aucune ligne de résultat.';
comment on column query_log.id is 'answer_id rendu par /v1/ask';
comment on column query_log.company_ids is 'Sociétés sous lesquelles la question a été posée (SEC-02)';
comment on column query_log.question is 'La question, ou le texte de la question pré-remplie';
comment on column query_log.preset_id is 'La question pré-remplie (CP-06), sinon vide';
comment on column query_log.proposal_id is 'La proposition d''achat du contexte, sinon vide';
comment on column query_log.engine is 'Le moteur qui a répondu, ou catalogue pour une question pré-remplie';
comment on column query_log.views is 'Les vues que nomme la requête exécutée (ou majoritaire, sur une abstention)';
comment on column query_log.sql is 'La requête exécutée, régénérée par sqlglot ; vide sur une abstention';
comment on column query_log.majority_sql is 'La requête du groupe majoritaire, gardée même sous le seuil';
comment on column query_log.row_count is 'Le nombre de lignes rendues, jamais les lignes';
comment on column query_log.latency_s is 'La durée de la réponse en secondes, attente du tour comprise';
comment on column query_log.code_commit is 'La version du code du service';
comment on column query_log.error is 'La classe de l''erreur d''une question sans réponse, jamais son message';

create index query_log_created_at on query_log (created_at);

create table correction (
    id bigint generated always as identity primary key,
    query_id uuid not null references query_log (id),
    created_at timestamptz not null default now(),
    user_login text not null,
    verdict text not null check (verdict in ('erronee', 'correcte')),
    corrected_sql text,
    comment text,
    review_status text not null default 'a_relire' check (review_status in ('a_relire', 'acceptee', 'rejetee')),
    reviewed_at timestamptz
);

comment on table correction is
    'Chaque signalement de /v1/feedback : la réponse signalée, le verdict, la requête corrigée, le commentaire '
    'et le statut de relecture (HITL-02).';
comment on column correction.query_id is 'La réponse signalée (query_log.id)';
comment on column correction.corrected_sql is 'La requête corrigée, telle que l''utilisateur l''a écrite, '
    'acceptée par l''analyse du bac à sable sans être exécutée';
comment on column correction.review_status is 'a_relire, puis acceptee ou rejetee à la relecture (HITL-04)';

create index correction_query_id on correction (query_id);
