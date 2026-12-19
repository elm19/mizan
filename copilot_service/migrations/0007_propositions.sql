-- v_propositions, sixième vue du copilote (cahier, § 8.2 ; CP-01, SEC-02 ; plan CP-01, décisions 1 et 2).
-- Rejouable. La table mizan_proposal vient de l'add-on mizan_smart_buyer (ODO-01), qu'une base peut ne pas avoir :
-- avec elle, la vraie vue ; sans elle, la même vue sans ligne, pour que le copilote et ses droits soient les mêmes
-- partout. Chaque branche convertit chaque colonne : create or replace view refuse de changer un type, et passe
-- ainsi d'une branche à l'autre dans les deux sens. Après l'installation de l'add-on sur une base qui a la vue vide,
-- rejouer les migrations donne la vraie ; après sa désinstallation, qui emporte la vue avec la table, la vide.
-- Ni le nom de qui a décidé, par minimisation des données, ni les options, ni l'état d'envoi au registre.
do $$
begin
    if to_regclass('public.mizan_proposal') is not null then
        create or replace view mizan_analytics.v_propositions with (security_barrier) as
        select m.id::int as proposition_id, m.name::text as proposition, m.date::date as date_proposition,
            m.company_id::int as societe_id, m.product_id::int as article_id,
            coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US')::text as article, p.default_code::text as reference,
            m.supplier_id::int as fournisseur_id, f.name::text as fournisseur,
            m.quantity::numeric as quantite_proposee, m.confidence::numeric as confiance,
            m.b1_quantity::numeric as quantite_b1, m.b0_min::numeric as min_b0, m.b0_max::numeric as max_b0,
            m.b0_quantity::numeric as quantite_b0, m.state::text as etat,
            m.final_quantity::numeric as quantite_finale, m.reason::text as motif,
            m.decided_at::date as date_decision, o.name::text as demande_de_prix,
            m.model_version::text as version_modele
        from mizan_proposal m
        join product_product p on p.id = m.product_id
        join product_template t on t.id = p.product_tmpl_id
        join res_partner f on f.id = m.supplier_id
        left join purchase_order o on o.id = m.purchase_order_id
        where m.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[]);
    else
        create or replace view mizan_analytics.v_propositions with (security_barrier) as
        select null::int as proposition_id, null::text as proposition, null::date as date_proposition,
            null::int as societe_id, null::int as article_id,
            null::text as article, null::text as reference,
            null::int as fournisseur_id, null::text as fournisseur,
            null::numeric as quantite_proposee, null::numeric as confiance,
            null::numeric as quantite_b1, null::numeric as min_b0, null::numeric as max_b0,
            null::numeric as quantite_b0, null::text as etat,
            null::numeric as quantite_finale, null::text as motif,
            null::date as date_decision, null::text as demande_de_prix,
            null::text as version_modele
        where false;
    end if;
end
$$;

comment on view mizan_analytics.v_propositions is
    'Propositions de commande de l''agent d''approvisionnement, une ligne par proposition : quantité proposée, '
    'confiance, quantités des règles B0 et B1, et décision de l''acheteur. Vide sur une base sans l''add-on '
    'mizan_smart_buyer';
comment on column mizan_analytics.v_propositions.proposition_id is 'Identifiant de la proposition';
comment on column mizan_analytics.v_propositions.proposition is 'Référence de la proposition (par exemple MZ00012)';
comment on column mizan_analytics.v_propositions.date_proposition is 'Jour de la proposition';
comment on column mizan_analytics.v_propositions.societe_id is 'Identifiant de la société de la proposition';
comment on column mizan_analytics.v_propositions.article_id is 'Identifiant de l''article (variante)';
comment on column mizan_analytics.v_propositions.article is
    'Nom de l''article, en français s''il est traduit, commun à ses variantes : les distinguer par article_id';
comment on column mizan_analytics.v_propositions.reference is 'Référence interne de l''article, peut être vide';
comment on column mizan_analytics.v_propositions.fournisseur_id is 'Identifiant du fournisseur proposé';
comment on column mizan_analytics.v_propositions.fournisseur is 'Nom du fournisseur proposé';
comment on column mizan_analytics.v_propositions.quantite_proposee is
    'Quantité que l''agent propose de commander, dans l''unité de l''article ; 0 : ne rien commander';
comment on column mizan_analytics.v_propositions.confiance is
    'Confiance de l''agent, de 0 à 1 : part des agents de l''ensemble d''accord avec la quantité proposée';
comment on column mizan_analytics.v_propositions.quantite_b1 is
    'Quantité que commanderait la règle B1 (la règle Min/Max d''Odoo, aux réglages optimaux)';
comment on column mizan_analytics.v_propositions.min_b0 is 'Min de la règle native d''Odoo (B0) au jour de la proposition';
comment on column mizan_analytics.v_propositions.max_b0 is 'Max de la règle native d''Odoo (B0) au jour de la proposition';
comment on column mizan_analytics.v_propositions.quantite_b0 is
    'Quantité que commanderait la règle native d''Odoo (B0) avec ce Min et ce Max';
comment on column mizan_analytics.v_propositions.etat is
    'Décision de l''acheteur : proposee (à décider), validee (quantité proposée acceptée), modifiee (autre '
    'quantité), rejetee';
comment on column mizan_analytics.v_propositions.quantite_finale is
    'Quantité décidée par l''acheteur, 0 pour une proposition rejetée ; vide tant que l''état est proposee';
comment on column mizan_analytics.v_propositions.motif is
    'Motif donné par l''acheteur, ou noté par Odoo quand la décision est prise dans Achats ; peut être vide';
comment on column mizan_analytics.v_propositions.date_decision is
    'Jour de la décision (UTC) ; vide tant que l''état est proposee';
comment on column mizan_analytics.v_propositions.demande_de_prix is
    'Numéro de la demande de prix de la proposition (par exemple P00002) ; vide sans commande à passer';
comment on column mizan_analytics.v_propositions.version_modele is 'Version du modèle qui a fait la proposition';

grant select on mizan_analytics.v_propositions to mizan_copilot;
