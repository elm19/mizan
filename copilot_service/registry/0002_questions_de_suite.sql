-- Questions de suite du copilote (plan CP-01, lot 2, décision 14).
--
-- Une suite (« Et en novembre ? ») est réécrite en question complète par le modèle local ; le moteur répond à la
-- question comprise, sur laquelle porte aussi un signalement. La ligne garde donc les trois : la question écrite
-- (question), la précédente et la comprise. Les lignes d'avant ce fichier n'ont ni l'une ni l'autre.

alter table query_log
    add column previous_question text,
    add column understood_question text;

comment on column query_log.question is 'La question telle qu''écrite, ou le texte de la question pré-remplie';
comment on column query_log.previous_question is
    'La question précédente que le panneau a envoyée, sinon vide';
comment on column query_log.understood_question is
    'La question à laquelle le moteur a répondu : la question écrite, ou sa réécriture si elle suit une question '
    'précédente ; vide pour une question pré-remplie, ou sans tour';
