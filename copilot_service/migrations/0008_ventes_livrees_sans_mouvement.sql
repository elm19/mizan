-- v_ventes_jour compte aussi les ventes livrées sans mouvement de stock. Rejouable : create or replace, colonnes,
-- types et droits inchangés.
-- Une ligne de commande confirmée peut porter une quantité livrée (qty_delivered) sans aucun mouvement terminé :
-- ventes reprises d'un autre logiciel, historique importé, données de démonstration. La 0004 ne les voyait pas. Elles
-- comptent au jour de la commande, seul jour connu. Une ligne qui a un mouvement terminé reste comptée par ses
-- mouvements seulement : rien n'est compté deux fois.
-- Les commentaires de la vue ne changent pas : ils sont dans les invites évaluées, dont un test fige l'empreinte.

create or replace view mizan_analytics.v_ventes_jour with (security_barrier) as
with mouvements as (
    select m.date::date as jour, m.company_id, coalesce(src.warehouse_id, dest.warehouse_id) as entrepot_id,
        m.product_id, coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US') as article, p.default_code as reference,
        case when dest.usage = 'customer' then m.quantity_product_uom else 0 end as livree,
        case when src.usage = 'customer' then m.quantity_product_uom else 0 end as retournee,
        -- Prix hors taxes par unité de l'article, en devise de la société : règles de sale.report (voir la 0004)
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
    union all
    select o.date_order::date, s.company_id, o.warehouse_id, s.product_id,
        coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US'), p.default_code,
        s.qty_delivered * (coalesce(su.factor, 1) / nullif(coalesce(pu.factor, 1), 0.0)), 0,
        s.price_reduce_taxexcl / (coalesce(su.factor, 1) / nullif(coalesce(pu.factor, 1), 0.0))
            / case coalesce(o.currency_rate, 0) when 0 then 1.0 else o.currency_rate end
    from sale_order_line s
    join sale_order o on o.id = s.order_id
    join product_product p on p.id = s.product_id
    join product_template t on t.id = p.product_tmpl_id
    join uom_uom pu on pu.id = t.uom_id
    left join uom_uom su on su.id = s.product_uom_id
    where o.state = 'sale' and t.type = 'consu' and s.qty_delivered > 0
        and not exists (select from stock_move m where m.sale_line_id = s.id and m.state = 'done')
        and s.company_id = any (string_to_array(nullif(current_setting('mizan.company_ids', true), ''), ',')::int[])
)
select v.jour, v.company_id as societe_id, v.entrepot_id, w.name as entrepot, v.product_id as article_id,
    v.article, v.reference, sum(v.livree) as quantite_livree, sum(v.retournee) as quantite_retournee,
    sum(v.livree - v.retournee) as quantite_nette, sum((v.livree - v.retournee) * v.prix) as montant_ht
from mouvements v
left join stock_warehouse w on w.id = v.entrepot_id
group by v.jour, v.company_id, v.entrepot_id, w.name, v.product_id, v.article, v.reference;
