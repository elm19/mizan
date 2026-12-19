-- Schéma des vues du copilote et rôle en lecture seule qui les lit (CP-01, SEC-01). Rejouable.

create schema if not exists mizan_analytics;
comment on schema mizan_analytics is
    'Vues analytiques de Mizan, documentées en français, que le copilote Text-to-SQL lit en lecture seule (CP-01)';

do $$
begin
    if not exists (select from pg_roles where rolname = 'mizan_copilot') then
        create role mizan_copilot nologin;
    end if;
end
$$;
comment on role mizan_copilot is
    'Rôle du copilote Mizan : lecture des vues de mizan_analytics, rien d''autre (SEC-01)';

-- Défense de plus : le bac à sable pose lui-même lecture seule et délai (SEC-03).
alter role mizan_copilot set default_transaction_read_only = on;
alter role mizan_copilot set statement_timeout = '5s';
alter role mizan_copilot set search_path = mizan_analytics;

grant usage on schema mizan_analytics to mizan_copilot;

-- Le rôle ne garde que les droits qu'on lui donne (plan CP-01-SEC, écarts 1 et 2). PUBLIC perd CREATE sur le
-- schéma public, que PostgreSQL 15 et suivants ne donnent plus, TEMPORARY et CONNECT sur cette base, et CONNECT
-- sur postgres et template1 : droits du serveur. Odoo se connecte en superutilisateur et n'en dépend pas.
-- Retour : grant create on schema public to public ; grant temporary, connect on database <base> to public ;
-- grant connect on database postgres, template1 to public.
revoke create on schema public from public;
do $$
begin
    execute format('revoke temporary, connect on database %I from public', current_database());
    execute format('grant connect on database %I to mizan_copilot', current_database());
end
$$;
revoke connect on database postgres, template1 from public;
