-- Les cinq vues du copilote (CP-01, SEC-02). Rejouable : create or replace, colonnes inchangées.
-- Chaque vue ne montre que les sociétés de la variable mizan.company_ids, posée par le service : liste
-- d'identifiants séparés par des virgules ; absente ou vide, aucune ligne. Dates : jour UTC, comme Odoo les stocke.
-- Quantités dans l'unité de l'article.

create or replace view mizan_analytics.v_stock_niveau with (security_barrier) as
with en_attente as (
    select m.product_id, m.product_qty, src.warehouse_id as depuis, dest.warehouse_id as vers
    from stock_move m
    join stock_location src on src.id = m.location_id
    join stock_location dest on dest.id = coalesce(m.forecasted_location_id, m.location_dest_id)
    where m.state in ('waiting', 'confirmed', 'assigned', 'partially_available')
), quantites as (
    select q.product_id, l.warehouse_id, q.quantity as en_main, q.reserved_quantity as reserve,
        0 as entrees, 0 as sorties
    from stock_quant q join stock_location l on l.id = q.location_id
    where l.warehouse_id is not null
    union all
    select product_id, vers, 0, 0, product_qty, 0 from en_attente
    where vers is not null and depuis is distinct from vers
    union all
    select product_id, depuis, 0, 0, 0, product_qty from en_attente
    where depuis is not null and vers is distinct from depuis
    union all
    select product_id, warehouse_id, 0, 0, 0, 0 from stock_warehouse_orderpoint where active
), niveaux as (
    select product_id, warehouse_id, sum(en_main) as en_main, sum(reserve) as reserve,
        sum(entrees) as entrees, sum(sorties) as sorties
    from quantites group by product_id, warehouse_id
)
select w.company_id as societe_id, w.id as entrepot_id, w.name as entrepot, p.id as article_id,
    coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US') as article, p.default_code as reference,
    n.en_main as stock_en_main, n.reserve as stock_reserve, n.entrees as entrees_prevues,
    n.sorties as sorties_prevues, n.en_main + n.entrees - n.sorties as stock_previsionnel,
    o.product_min_qty as stock_min, o.product_max_qty as stock_max, o.daily_demand as demande_journaliere
from niveaux n
join stock_warehouse w on w.id = n.warehouse_id
join product_product p on p.id = n.product_id
join product_template t on t.id = p.product_tmpl_id
left join lateral (
    select product_min_qty, product_max_qty, daily_demand from stock_warehouse_orderpoint
    where active and product_id = p.id and warehouse_id = w.id
    order by location_id = w.lot_stock_id desc, id limit 1
) o on true
where w.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[]);

comment on view mizan_analytics.v_stock_niveau is
    'Niveau de stock, une ligne par article et entrepôt. Stock en main et prévisionnel selon la règle de '
    'virtual_available d''Odoo 20 (stock, product.py, _compute_quantities_dict, contexte warehouse_id) : quants '
    'des emplacements de l''entrepôt, plus les mouvements en attente qui y entrent, moins ceux qui en sortent';
comment on column mizan_analytics.v_stock_niveau.societe_id is 'Identifiant de la société de l''entrepôt';
comment on column mizan_analytics.v_stock_niveau.entrepot_id is 'Identifiant de l''entrepôt';
comment on column mizan_analytics.v_stock_niveau.entrepot is 'Nom de l''entrepôt';
comment on column mizan_analytics.v_stock_niveau.article_id is 'Identifiant de l''article (variante)';
comment on column mizan_analytics.v_stock_niveau.article is
    'Nom de l''article, en français s''il est traduit, commun à ses variantes : les distinguer par article_id';
comment on column mizan_analytics.v_stock_niveau.reference is 'Référence interne de l''article, peut être vide';
comment on column mizan_analytics.v_stock_niveau.stock_en_main is
    'Quantité physiquement en stock dans les emplacements de l''entrepôt (qty_available d''Odoo)';
comment on column mizan_analytics.v_stock_niveau.stock_reserve is
    'Part du stock en main déjà réservée pour des mouvements sortants';
comment on column mizan_analytics.v_stock_niveau.entrees_prevues is
    'Quantité des mouvements en attente qui entreront dans l''entrepôt (réceptions, transferts)';
comment on column mizan_analytics.v_stock_niveau.sorties_prevues is
    'Quantité des mouvements en attente qui sortiront de l''entrepôt (livraisons, transferts)';
comment on column mizan_analytics.v_stock_niveau.stock_previsionnel is
    'Stock en main + entrées prévues − sorties prévues (virtual_available d''Odoo)';
comment on column mizan_analytics.v_stock_niveau.stock_min is
    'Min du point de commande actif de l''entrepôt (celui de son stock principal s''il y en a plusieurs) ; '
    'vide sans point de commande';
comment on column mizan_analytics.v_stock_niveau.stock_max is 'Max du même point de commande ; vide sans point de commande';
comment on column mizan_analytics.v_stock_niveau.demande_journaliere is
    'Demande journalière enregistrée sur le même point de commande (daily_demand d''Odoo)';

create or replace view mizan_analytics.v_ventes_jour with (security_barrier) as
with mouvements as (
    select m.date::date as jour, m.company_id, coalesce(src.warehouse_id, dest.warehouse_id) as entrepot_id,
        m.product_id, coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US') as article, p.default_code as reference,
        case when dest.usage = 'customer' then m.product_qty else 0 end as livree,
        case when src.usage = 'customer' then m.product_qty else 0 end as retournee,
        -- Prix hors taxes par unité de l'article, en devise de la société : règles de sale.report (sale,
        -- report/sale_report.py, _select_dict : uom_ratio et order_rate ; consolidation à 1, une seule société)
        s.price_reduce_taxexcl / (coalesce(su.factor, 1) / nullif(coalesce(pu.factor, 1), 0.0))
            / case coalesce(o.currency_rate, 0) when 0 then 1.0 else o.currency_rate end as prix
    from stock_move m
    join stock_location src on src.id = m.location_id
    join stock_location dest on dest.id = m.location_dest_id
    join product_product p on p.id = m.product_id
    join product_template t on t.id = p.product_tmpl_id
    join uom_uom pu on pu.id = t.uom_id
    left join sale_order_line s on s.id = m.sale_line_id
    left join sale_order o on o.id = s.order_id
    left join uom_uom su on su.id = s.product_uom_id
    where m.state = 'done' and 'customer' in (src.usage, dest.usage)
        and m.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[])
)
select v.jour, v.company_id as societe_id, v.entrepot_id, w.name as entrepot, v.product_id as article_id,
    v.article, v.reference, sum(v.livree) as quantite_livree, sum(v.retournee) as quantite_retournee,
    sum(v.livree - v.retournee) as quantite_nette, sum((v.livree - v.retournee) * v.prix) as montant_ht
from mouvements v
left join stock_warehouse w on w.id = v.entrepot_id
group by v.jour, v.company_id, v.entrepot_id, w.name, v.product_id, v.article, v.reference;

comment on view mizan_analytics.v_ventes_jour is
    'Ventes livrées, une ligne par jour, article et entrepôt : mouvements terminés vers un client, moins les '
    'retours venant d''un client, comme la demande de _get_daily_demand d''Odoo 20 (stock, stock_orderpoint.py), '
    'restreinte ici aux mouvements terminés et aux clients. Montant : prix de la ligne de vente remise déduite '
    'et hors taxes (price_reduce_taxexcl), ramené à l''unité de l''article et à la devise de la société comme '
    'dans sale.report (uom_ratio, order_rate)';
comment on column mizan_analytics.v_ventes_jour.jour is 'Jour du mouvement (date effective, UTC)';
comment on column mizan_analytics.v_ventes_jour.societe_id is 'Identifiant de la société du mouvement';
comment on column mizan_analytics.v_ventes_jour.entrepot_id is
    'Identifiant de l''entrepôt d''où part la livraison ou où revient le retour ; vide hors entrepôt';
comment on column mizan_analytics.v_ventes_jour.entrepot is 'Nom de l''entrepôt';
comment on column mizan_analytics.v_ventes_jour.article_id is 'Identifiant de l''article (variante)';
comment on column mizan_analytics.v_ventes_jour.article is
    'Nom de l''article, en français s''il est traduit, commun à ses variantes : les distinguer par article_id';
comment on column mizan_analytics.v_ventes_jour.reference is 'Référence interne de l''article, peut être vide';
comment on column mizan_analytics.v_ventes_jour.quantite_livree is 'Quantité livrée aux clients ce jour-là';
comment on column mizan_analytics.v_ventes_jour.quantite_retournee is 'Quantité retournée par les clients ce jour-là';
comment on column mizan_analytics.v_ventes_jour.quantite_nette is 'Quantité livrée moins quantité retournée';
comment on column mizan_analytics.v_ventes_jour.montant_ht is
    'Montant hors taxes, remise déduite, net des retours, en devise de la société au taux de la commande ; '
    'seuls les mouvements rattachés à une ligne de vente comptent, vide s''il n''y en a aucun';

create or replace view mizan_analytics.v_achats_lignes with (security_barrier) as
select l.id as ligne_id, o.name as commande, l.company_id as societe_id, l.partner_id as fournisseur_id,
    f.name as fournisseur, p.id as article_id, coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US') as article,
    p.default_code as reference, o.state as etat, l.product_uom_qty::numeric as quantite_commandee,
    l.qty_received * lu.factor / pu.factor as quantite_recue, coalesce(r.a_temps, 0) as quantite_a_temps,
    l.price_unit_product_uom as prix_unitaire, o.date_order::date as date_commande,
    l.date_planned::date as date_prevue, l.date_promised::date as date_promise, r.reception as date_reception,
    r.reception - l.date_promised::date as retard_jours
from purchase_order_line l
join purchase_order o on o.id = l.order_id
join res_partner f on f.id = l.partner_id
join product_product p on p.id = l.product_id
join product_template t on t.id = p.product_tmpl_id
join uom_uom lu on lu.id = l.uom_id
join uom_uom pu on pu.id = t.uom_id
left join lateral (
    select sum(m.quantity_product_uom) filter (where m.date::date <= l.date_promised::date) as a_temps,
        max(m.date::date) filter (where src.usage = 'supplier') as reception
    from stock_move m join stock_location src on src.id = m.location_id
    where m.purchase_line_id = l.id and m.state = 'done'
) r on true
where t.type <> 'service'
    and l.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[]);

comment on view mizan_analytics.v_achats_lignes is
    'Lignes de commande d''achat, une ligne par ligne de commande, hors services';
comment on column mizan_analytics.v_achats_lignes.ligne_id is 'Identifiant de la ligne de commande d''achat';
comment on column mizan_analytics.v_achats_lignes.commande is 'Numéro de la commande d''achat (par exemple P00002)';
comment on column mizan_analytics.v_achats_lignes.societe_id is 'Identifiant de la société de la ligne';
comment on column mizan_analytics.v_achats_lignes.fournisseur_id is 'Identifiant du fournisseur';
comment on column mizan_analytics.v_achats_lignes.fournisseur is 'Nom du fournisseur';
comment on column mizan_analytics.v_achats_lignes.article_id is 'Identifiant de l''article (variante)';
comment on column mizan_analytics.v_achats_lignes.article is
    'Nom de l''article, en français s''il est traduit, commun à ses variantes : les distinguer par article_id';
comment on column mizan_analytics.v_achats_lignes.reference is 'Référence interne de l''article, peut être vide';
comment on column mizan_analytics.v_achats_lignes.etat is
    'État de la commande dans Odoo : draft (demande de prix), sent (envoyée), to approve (à approuver), '
    'purchase (confirmée), cancel (annulée)';
comment on column mizan_analytics.v_achats_lignes.quantite_commandee is 'Quantité commandée';
comment on column mizan_analytics.v_achats_lignes.quantite_recue is 'Quantité reçue à ce jour, retours déduits (qty_received d''Odoo)';
comment on column mizan_analytics.v_achats_lignes.quantite_a_temps is
    'Quantité des mouvements terminés de la ligne datés au plus tard du jour promis, comme on_time_rate '
    '(purchase_stock, res_partner.py) : les retours au fournisseur y comptent aussi';
comment on column mizan_analytics.v_achats_lignes.prix_unitaire is
    'Prix unitaire hors taxes et avant remise par unité de l''article, dans la devise de la commande';
comment on column mizan_analytics.v_achats_lignes.date_commande is 'Date de la commande';
comment on column mizan_analytics.v_achats_lignes.date_prevue is 'Date d''arrivée prévue de la ligne';
comment on column mizan_analytics.v_achats_lignes.date_promise is 'Date de livraison promise par le fournisseur';
comment on column mizan_analytics.v_achats_lignes.date_reception is
    'Date de la dernière réception terminée venant du fournisseur ; vide tant que rien n''est reçu';
comment on column mizan_analytics.v_achats_lignes.retard_jours is
    'Date de réception − date promise, en jours (négatif : en avance) ; vide sans réception ou sans promesse';

create or replace view mizan_analytics.v_fournisseurs_perf with (security_barrier) as
select societe_id, fournisseur_id, fournisseur, date_trunc('month', date_commande::timestamp)::date as mois,
    count(*) as lignes_recues, sum(quantite_commandee) as quantite_commandee,
    sum(quantite_a_temps) as quantite_a_temps,
    100 * sum(quantite_a_temps) / nullif(sum(quantite_commandee), 0) as taux_ponctualite,
    avg(date_reception - date_commande) as delai_moyen_jours, avg(retard_jours) as retard_moyen_jours
from mizan_analytics.v_achats_lignes
where etat = 'purchase' and quantite_recue <> 0 and date_promise is not null
    and societe_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[])
group by societe_id, fournisseur_id, fournisseur, date_trunc('month', date_commande::timestamp);

comment on view mizan_analytics.v_fournisseurs_perf is
    'Performance des fournisseurs, une ligne par fournisseur et mois de commande, sur les lignes que retient '
    'on_time_rate d''Odoo 20 (purchase_stock, res_partner.py) : commandes confirmées, lignes reçues au moins en '
    'partie, avec une date promise. Le taux d''Odoo, sur 365 jours glissants, se recalcule à partir de '
    'v_achats_lignes';
comment on column mizan_analytics.v_fournisseurs_perf.societe_id is 'Identifiant de la société des lignes';
comment on column mizan_analytics.v_fournisseurs_perf.fournisseur_id is 'Identifiant du fournisseur';
comment on column mizan_analytics.v_fournisseurs_perf.fournisseur is 'Nom du fournisseur';
comment on column mizan_analytics.v_fournisseurs_perf.mois is 'Premier jour du mois de commande';
comment on column mizan_analytics.v_fournisseurs_perf.lignes_recues is 'Nombre de lignes reçues au moins en partie';
comment on column mizan_analytics.v_fournisseurs_perf.quantite_commandee is 'Quantité commandée sur ces lignes';
comment on column mizan_analytics.v_fournisseurs_perf.quantite_a_temps is
    'Quantité reçue au plus tard le jour promis sur ces lignes (voir v_achats_lignes.quantite_a_temps)';
comment on column mizan_analytics.v_fournisseurs_perf.taux_ponctualite is
    'Taux de ponctualité en % : quantité à temps / quantité commandée × 100';
comment on column mizan_analytics.v_fournisseurs_perf.delai_moyen_jours is
    'Délai moyen entre la commande et la dernière réception, en jours';
comment on column mizan_analytics.v_fournisseurs_perf.retard_moyen_jours is
    'Retard moyen de la dernière réception sur la date promise, en jours (négatif : en avance)';

create or replace view mizan_analytics.v_commandes_en_cours with (security_barrier) as
select 'achat' as type, l.id as ligne_id, o.name as commande, l.company_id as societe_id,
    o.partner_id as partenaire_id, a.name as partenaire, p.id as article_id,
    coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US') as article, p.default_code as reference,
    (l.product_qty - l.qty_received) * u.factor / pu.factor as quantite_restante,
    l.date_planned::date as date_prevue
from purchase_order_line l
join purchase_order o on o.id = l.order_id
join res_partner a on a.id = o.partner_id
join product_product p on p.id = l.product_id
join product_template t on t.id = p.product_tmpl_id
join uom_uom u on u.id = l.uom_id
join uom_uom pu on pu.id = t.uom_id
where o.state = 'purchase' and t.type = 'consu' and l.product_qty > l.qty_received
    and l.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[])
union all
select 'vente', l.id, o.name, l.company_id, o.partner_id, a.name, p.id,
    coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US'), p.default_code,
    (l.product_uom_qty - l.qty_delivered) * u.factor / pu.factor,
    coalesce(o.commitment_date, o.date_order + l.customer_lead * interval '1 day')::date
from sale_order_line l
join sale_order o on o.id = l.order_id
join res_partner a on a.id = o.partner_id
join product_product p on p.id = l.product_id
join product_template t on t.id = p.product_tmpl_id
join uom_uom u on u.id = l.product_uom_id
join uom_uom pu on pu.id = t.uom_id
where o.state = 'sale' and t.type = 'consu' and l.product_uom_qty > l.qty_delivered
    and l.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[]);

comment on view mizan_analytics.v_commandes_en_cours is
    'Commandes en cours, une ligne par ligne d''achat confirmée pas encore toute reçue ou ligne de vente '
    'confirmée pas encore toute livrée, pour les seuls biens (type consu : ni services, ni combos)';
comment on column mizan_analytics.v_commandes_en_cours.type is 'achat ou vente';
comment on column mizan_analytics.v_commandes_en_cours.ligne_id is
    'Identifiant de la ligne de commande d''achat ou de vente (selon type)';
comment on column mizan_analytics.v_commandes_en_cours.commande is 'Numéro de la commande (P… pour un achat, S… pour une vente)';
comment on column mizan_analytics.v_commandes_en_cours.societe_id is 'Identifiant de la société de la ligne';
comment on column mizan_analytics.v_commandes_en_cours.partenaire_id is 'Identifiant du fournisseur ou du client';
comment on column mizan_analytics.v_commandes_en_cours.partenaire is 'Nom du fournisseur ou du client';
comment on column mizan_analytics.v_commandes_en_cours.article_id is 'Identifiant de l''article (variante)';
comment on column mizan_analytics.v_commandes_en_cours.article is
    'Nom de l''article, en français s''il est traduit, commun à ses variantes : les distinguer par article_id';
comment on column mizan_analytics.v_commandes_en_cours.reference is 'Référence interne de l''article, peut être vide';
comment on column mizan_analytics.v_commandes_en_cours.quantite_restante is
    'Quantité restant à recevoir (achat) ou à livrer (vente)';
comment on column mizan_analytics.v_commandes_en_cours.date_prevue is
    'Arrivée prévue de la ligne d''achat ; pour une vente, date d''engagement de la commande, sinon date de '
    'commande + délai client de la ligne (date prévue de livraison d''Odoo)';

grant select on mizan_analytics.v_stock_niveau, mizan_analytics.v_ventes_jour, mizan_analytics.v_achats_lignes,
    mizan_analytics.v_fournisseurs_perf, mizan_analytics.v_commandes_en_cours to mizan_copilot;
