-- v_ventes_jour compte la quantité réellement déplacée (CP-01, plan SIM-06, décision 14). Rejouable : create or
-- replace, colonnes et droits inchangés.
-- La 0002 sommait product_qty, la quantité demandée : une livraison partielle dont le reliquat est refusé y
-- comptait en entier. quantity_product_uom est la quantité déplacée, dans l'unité de l'article, comme dans
-- v_achats_lignes. Le rapprochement avec _get_daily_demand d'Odoo est retiré : Odoo y lit la quantité demandée.

create or replace view mizan_analytics.v_ventes_jour with (security_barrier) as
with mouvements as (
    select m.date::date as jour, m.company_id, coalesce(src.warehouse_id, dest.warehouse_id) as entrepot_id,
        m.product_id, coalesce(t.name ->> 'fr_FR', t.name ->> 'en_US') as article, p.default_code as reference,
        case when dest.usage = 'customer' then m.quantity_product_uom else 0 end as livree,
        case when src.usage = 'customer' then m.quantity_product_uom else 0 end as retournee,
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
    'Ventes livrées, une ligne par jour, article et entrepôt : quantités réellement déplacées par les mouvements '
    'terminés vers un client, moins les retours venant d''un client. Une livraison partielle compte ce qui est '
    'parti, pas ce qui était demandé : la demande non servie n''y figure pas. Montant : prix de la ligne de vente '
    'remise déduite et hors taxes (price_reduce_taxexcl), ramené à l''unité de l''article et à la devise de la '
    'société comme dans sale.report (uom_ratio, order_rate)';
comment on column mizan_analytics.v_ventes_jour.quantite_livree is
    'Quantité réellement livrée aux clients ce jour-là, et non la quantité commandée';
comment on column mizan_analytics.v_ventes_jour.quantite_retournee is
    'Quantité réellement retournée par les clients ce jour-là';
