-- Fiches d'Odoo lues par JSON-2 (plan CP-08, décision 7).
--
-- Une fiche n'a pas de requête SQL : sa ligne porte le moteur json-2, aucun modèle, une confiance de 1, le nombre de
-- fiches lues et l'appel exécuté. Le contenu d'une fiche n'est jamais gardé, ni la clé de lecture de l'acheteur. Les
-- réponses d'avant ce fichier et toutes les autres n'ont pas d'appel.

alter table query_log add column odoo_call text;

comment on column query_log.odoo_call is
    'Appel JSON-2 exécuté pour une fiche d''Odoo : modèle, méthode, recherche et champs ; vide pour une requête SQL';
