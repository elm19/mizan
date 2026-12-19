-- Rôle du schéma brut de CP-09 (plan QR2, lot 2, décision 2). Rejouable.
-- mizan_copilot_brut lit, sur mizan20_hist seulement, les colonnes des tables d'Odoo du périmètre que lisent
-- les vues de mizan_analytics et les sql_brut du jeu, plus id et company_id de chaque table qui les a : la liste
-- de eval/text2sql/schema-brut.json, qu'un test compare aux grant ci-dessous. Il ne lit ni les vues ni une
-- autre table, et n'isole pas les sociétés : SEC-02 ne vaut que pour les vues. Sur une autre base, rien.
-- La connexion et le mot de passe passent par set_role_password.py --role mizan_copilot_brut (Marc).
do $$
begin
    if current_database() <> 'mizan20_hist' then
        return;
    end if;
    if not exists (select from pg_roles where rolname = 'mizan_copilot_brut') then
        create role mizan_copilot_brut nologin;
    end if;
    comment on role mizan_copilot_brut is
        'Rôle du schéma brut de CP-09 : colonnes accordées des tables d''Odoo du périmètre, sur mizan20_hist';
    -- Les bornes de mizan_copilot (migrations 0001 et 0003) ; temp_file_limit est réservé au superutilisateur.
    alter role mizan_copilot_brut set default_transaction_read_only = 'on';
    alter role mizan_copilot_brut set statement_timeout = '5s';
    alter role mizan_copilot_brut set temp_file_limit = '256MB';
    alter role mizan_copilot_brut set search_path = 'public';
    grant connect on database mizan20_hist to mizan_copilot_brut;
    grant usage on schema public to mizan_copilot_brut;
    -- Le rôle ne garde que la liste : retirer un droit de table retire aussi ceux de ses colonnes.
    revoke all on all tables in schema public from mizan_copilot_brut;
    grant select (id, product_tmpl_id, default_code) on public.product_product to mizan_copilot_brut;
    grant select (id, uom_id, company_id, type, name) on public.product_template to mizan_copilot_brut;
    grant select (id, partner_id, company_id, name, state, date_order) on public.purchase_order to mizan_copilot_brut;
    grant select (id, product_id, uom_id, order_id, company_id, partner_id, product_qty, price_unit_product_uom, qty_received, date_planned, product_uom_qty, date_promised) on public.purchase_order_line to mizan_copilot_brut;
    grant select (id) on public.res_company to mizan_copilot_brut;
    grant select (id, company_id, name) on public.res_partner to mizan_copilot_brut;
    grant select (id, company_id, partner_id, name, state, currency_rate, commitment_date, date_order) on public.sale_order to mizan_copilot_brut;
    grant select (id, product_id, order_id, company_id, product_uom_id, customer_lead, product_uom_qty, price_reduce_taxexcl, qty_delivered) on public.sale_order_line to mizan_copilot_brut;
    grant select (id, company_id, warehouse_id, usage) on public.stock_location to mizan_copilot_brut;
    grant select (id, product_id, company_id, location_id, location_dest_id, forecasted_location_id, state, product_qty, quantity_product_uom, date, purchase_line_id, sale_line_id) on public.stock_move to mizan_copilot_brut;
    grant select (id, company_id) on public.stock_move_line to mizan_copilot_brut;
    grant select (id, product_id, company_id, location_id, quantity, reserved_quantity) on public.stock_quant to mizan_copilot_brut;
    grant select (id, company_id, lot_stock_id, name) on public.stock_warehouse to mizan_copilot_brut;
    grant select (id, warehouse_id, location_id, product_id, company_id, product_min_qty, product_max_qty, daily_demand, active) on public.stock_warehouse_orderpoint to mizan_copilot_brut;
    grant select (id, factor) on public.uom_uom to mizan_copilot_brut;
end
$$;
