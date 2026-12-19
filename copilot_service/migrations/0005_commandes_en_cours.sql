-- v_commandes_en_cours suit la règle d'Odoo (CP-01, plan CP-05, décision 2). Rejouable : create or replace,
-- colonnes, quantité restante, date prévue et droits inchangés.
-- La 0002 gardait toute ligne dont le reste était positif. Or un reliquat refusé ou une livraison annulée laisse un
-- reste sans aucun mouvement en attente : Odoo n'attend plus rien, la vente est livrée ou l'achat reçu. sale_stock
-- (_compute_qty_to_deliver) masque le reste d'une ligne de vente dont tous les mouvements sont done ou cancel ;
-- purchase_stock (_compute_receipt_status) tient une commande d'achat pour reçue quand tous ses transferts sont
-- done ou cancel. La vue applique la règle des ventes aux deux côtés, ligne par ligne : une ligne n'est en cours
-- que si l'un de ses mouvements n'est ni done ni cancel.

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
    and exists (select 1 from stock_move m where m.purchase_line_id = l.id and m.state not in ('done', 'cancel'))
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
    and exists (select 1 from stock_move m where m.sale_line_id = l.id and m.state not in ('done', 'cancel'))
    and l.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[]);

comment on view mizan_analytics.v_commandes_en_cours is
    'Commandes en cours, une ligne par ligne d''achat confirmée pas encore toute reçue ou ligne de vente '
    'confirmée pas encore toute livrée, pour les seuls biens (type consu : ni services, ni combos), et seulement '
    'si un mouvement de stock de la ligne est encore en attente (ni terminé, ni annulé). Règle d''Odoo : un '
    'reliquat refusé ou une livraison annulée laisse un reste qu''Odoo n''attend plus, la vente est livrée ou '
    'l''achat reçu';
comment on column mizan_analytics.v_commandes_en_cours.quantite_restante is
    'Quantité restant à recevoir (achat) ou à livrer (vente), sur une ligne qui a encore un mouvement en attente';
