-- Bornes du serveur pour le rôle du copilote (SEC-03, plan CP-01-SEC, écart 6). Rejouable.

-- Fichiers temporaires d'une requête (tris, hachages, CTE matérialisées) : 256 Mo au plus. Réglage réservé au
-- superutilisateur : le rôle ne peut ni le lever ni le changer. Il ne borne pas la mémoire d'une expression,
-- que seule l'analyse du bac à sable limite.
alter role mizan_copilot set temp_file_limit = '256MB';
