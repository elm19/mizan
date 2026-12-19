-- Relecture des signalements (plan HITL-04, lot 1, décision 1).
--
-- Un signalement au statut a_relire est accepté ou rejeté par copilot_service/scripts/relire_signalements.py. La
-- requête retenue va dans eval/text2sql/corrections.jsonl ; le registre garde qui a relu, et pourquoi un
-- signalement est rejeté. Les signalements d'avant ce fichier n'ont ni l'un ni l'autre.

alter table correction
    add column reviewed_by text,
    add column review_note text;

comment on column correction.reviewed_at is 'Date de la relecture ; vide tant que le signalement est à relire';
comment on column correction.reviewed_by is
    'Nom du relecteur, gardé au registre seulement, jamais dans corrections.jsonl';
comment on column correction.review_note is 'Motif d''un rejet';
