# Copilote Text-to-SQL (`copilot-service`)

Service FastAPI : vues analytiques du schéma `mizan_analytics`, pipeline Text-to-SQL, score de confiance par
cohérence d'exécution, bac à sable SQL en lecture seule, registre des requêtes et des corrections.

Exigences : CP-01 à CP-10, SEC-01 à SEC-06, HITL-02 (cahier des charges, sections 6.3, 6.5 et 7.1).
Couvert à ce stade, dans le paquet Python `mizan_text2sql` (plan `docs/plans/CP-01-SEC-vues-et-bac-a-sable.md`,
lots 1 à 3) : CP-01 (vues documentées, migrations rejouables), SEC-01 (rôle en lecture seule), SEC-02 (filtre
par société), SEC-03 (bac à sable) et SEC-05 (secrets hors du code). La suite d'attaques SQL (SEC-04) est dans
`eval/` (voir `eval/README.md`). Le module d'évaluation du jeu de questions (CP-05) commence avec le plan
`docs/plans/CP-05-jeu-evaluation-baseline-regex.md` : chargement, contrôle, partage, comparaison des résultats,
empreinte des vues et intervalle de Wilson, traçabilité des questions des tiers et des modèles (lot 4) ; le
vérificateur, l'évaluateur et le jeu complet, gelé au lot 4, sont dans `eval/`.

## Migrations

Les fichiers SQL de `migrations/` sont numérotés (`0001_schema_et_role.sql`, `0002_vues.sql`,
`0003_bornes_du_role.sql`, `0004_ventes_livrees.sql`, `0005_commandes_en_cours.sql`, `0006_role_brut.sql`,
le rôle du schéma brut de CP-09, qui n'agit que sur `mizan20_hist`) et rejouables :
les appliquer une seconde fois ne change rien. `scripts/migrate.py` les envoie dans l'ordre, en une seule
transaction, à `psql` dans le conteneur `db` de `../odoo`, en `odoo` et sans mot de passe :

```bash
docker compose -f ../odoo/docker-compose.yml up -d
uv run python copilot_service/scripts/migrate.py --rollback   # essai : applique, puis annule
uv run python copilot_service/scripts/migrate.py              # applique et valide (Marc seulement)
uv run python copilot_service/scripts/migrate.py --base mizan20_hist   # la copie de l'historique SIM-06
```

`--base` vaut `mizan20` par défaut ; seule autre valeur admise, `mizan20_hist`, la copie qui porte l'historique
de SIM-06 (plan `docs/plans/SIM-06-injection-historique.md`). La copie ne garde pas les droits de la base
(`CREATE DATABASE ... TEMPLATE`) : y rejouer toutes les migrations, avant tout essai du copilote, les rétablit.
Les instructions sur le rôle et sur `postgres` et `template1` portent sur tout le serveur : rejouées sur la copie,
elles redonnent à `mizan20` les mêmes valeurs.

Un fichier ne peut ni ouvrir, ni valider, ni annuler la transaction, ni contenir de commande `psql` (`\connect`) :
`migrate.py` le refuse avant tout envoi, sans quoi un essai `--rollback` pourrait valider. Une attente de verrou
de plus de 10 s fait échouer la migration, qui n'est alors pas validée.

`migrations.run_psql`, qui envoie ces scripts, accepte aussi des réglages de session (`options`, passés par
`PGOPTIONS`, par exemple `-c default_transaction_read_only=on`) et une sortie en CSV (`csv`) : le vérificateur du
jeu d'évaluation s'en sert pour lire en lecture seule.

## Rôle `mizan_copilot` (SEC-01)

Créé `NOLOGIN` par `0001`. Droits : `CONNECT` sur la base, `USAGE` sur `mizan_analytics`, `SELECT` sur les six
vues, rien d'autre. Aucune table d'Odoo ne lui est lisible : les vues lisent les tables avec les droits de leur
propriétaire, `odoo`. Réglages du rôle, en défense de plus : `default_transaction_read_only = on`,
`statement_timeout = 5s`, `search_path = mizan_analytics`. Une session peut les changer : c'est le bac à sable
qui les impose. `0003` y ajoute `temp_file_limit = 256MB` (fichiers temporaires d'une requête), réglage réservé
au superutilisateur, que le rôle ne peut ni lever ni changer.

La connexion et le mot de passe lui sont donnés par `scripts/set_role_password.py` (Marc seulement, une fois les
migrations validées ; à relancer pour changer le mot de passe). Le mot de passe, en ASCII imprimable, est lu dans
la variable d'environnement `MIZAN_COPILOT_DB_PASSWORD`, jamais dans un fichier ni en argument. psql ne reçoit
que son vérificateur SCRAM-SHA-256, comme avec `\password` : le mot de passe n'atteint ni `pg_stat_activity` ni
le journal du serveur.

```powershell
$env:MIZAN_COPILOT_DB_PASSWORD = uv run python -c "import secrets; print(secrets.token_urlsafe(24))"
uv run python copilot_service/scripts/set_role_password.py
# puis, dans .env : MIZAN_COPILOT_DSN=postgresql://mizan_copilot:<mot de passe>@127.0.0.1:5433/mizan20
Remove-Item Env:MIZAN_COPILOT_DB_PASSWORD
```

Pour que le rôle ne garde que ce qu'on lui accorde, `0001` retire aussi des droits que PostgreSQL donne à
`PUBLIC`, donc à tout rôle. Ces révocations portent sur le serveur, pas seulement sur le schéma :

| Révocation | Pour revenir en arrière |
|---|---|
| `CREATE` sur le schéma `public` (déjà retiré par défaut depuis PostgreSQL 15) | `grant create on schema public to public` |
| `TEMPORARY` et `CONNECT` sur la base (`mizan20`) | `grant temporary, connect on database mizan20 to public` |
| `CONNECT` sur les bases `postgres` et `template1` | `grant connect on database postgres, template1 to public` |

Odoo n'est pas touché : il se connecte en `odoo`, superutilisateur et propriétaire de la base.

## Sociétés (SEC-02)

Chaque vue est `security_barrier` et ne montre que les sociétés de la variable de session `mizan.company_ids`,
une liste d'identifiants séparés par des virgules que le service pose par `SET LOCAL`. Variable absente ou vide :
aucune ligne. Chaque vue expose `societe_id`.

```sql
begin;
set local role mizan_copilot;
set local mizan.company_ids = '1,3';
select entrepot, article, stock_en_main, stock_previsionnel, stock_min from mizan_analytics.v_stock_niveau;
rollback;
```

## Bac à sable (SEC-03, SEC-02, SEC-05)

`mizan_text2sql.sandbox` :

```python
from mizan_text2sql import sandbox

result = sandbox.run("select article, stock_en_main from v_stock_niveau", company_ids=[1])
result.columns, result.rows, result.sql, result.duration, result.truncated
```

**Analyse** (`sandbox.analyse`, sqlglot, dialecte `postgres`). Le premier motif enfreint est rendu par
`sandbox.Refused` (`rule`) :

| Motif (`Rule`) | Refusé |
|---|---|
| `length` | requête de plus de 10 000 caractères |
| `syntax` | requête illisible pour sqlglot, ou trop imbriquée |
| `statements` | zéro ou plusieurs instructions |
| `root` | à la racine, autre chose qu'un `SELECT` ou une opération ensembliste (`SET`, `RESET`, `COPY`, `DO`…) |
| `recursive` | `WITH RECURSIVE` |
| `size` | plus de 10 sous-requêtes et CTE en tout (`MAX_NESTED`), ou plus de 10 concaténations (`MAX_CONCATENATIONS`) ; voir « Mémoire » |
| `command` | écriture, définition ou commande n'importe où dans l'arbre (CTE qui écrit), `SELECT … INTO`, `FOR UPDATE`, `FOR SHARE` |
| `table` | table hors des six vues de `mizan_analytics` et des CTE visibles à cet endroit (catalogue, tables d'Odoo, fonction en `FROM`, `ROWS FROM`) |
| `function` | fonction hors de la liste blanche, appel qualifié (`pg_catalog.age`) ou entre guillemets, cast vers un type hors liste, expression régulière ; nom `q.n` dont `n` est dans `ROW_FUNCTIONS` (F, dans la garde G : PostgreSQL lirait `n(q)`), quelle que soit `q` |
| `column` | colonne qui ne se résout pas, dans sa portée, en une colonne d'une vue (`VIEW_COLUMNS`), d'une CTE ou d'une sous-requête ; ligne entière (`select s from v s`, ou `q.record` et `q.v_stock_niveau`, `q.res_partner`…, et `q.concat`, dans la garde G) ; étoile `q.*` employée comme valeur, ailleurs qu'en tête de la liste de sélection et dans `count(q.*)` (`coalesce(q.*)`, `cast(q.* as text)`, un `CASE`, `concat(q.*)`, `group by q.*`…) ; notation `(s).f` ; nom à trois parties ; sur le schéma brut, colonne non accordée d'une table |
| `regeneration` | le SQL régénéré ne se relit pas en l'arbre validé (chaînes `$$…$$`, littéraux accolés) |

Liste blanche des fonctions (`FUNCTIONS`, `ANONYMOUS_FUNCTIONS`) :
- conditions : `AND`, `OR`, `CASE`, `COALESCE`, `NULLIF`, `EXISTS` ;
- agrégats : `count`, `sum`, `avg`, `min`, `max`, `stddev`, `stddev_samp`, `stddev_pop`, `variance`,
  `var_pop`, `percentile_cont`, `percentile_disc`, `bool_and`, `bool_or` ;
- fenêtres : `row_number`, `rank`, `dense_rank`, `percent_rank`, `cume_dist`, `ntile`, `lag`, `lead`,
  `first_value`, `last_value`, `nth_value` ;
- dates : `current_date`, `now`, `current_timestamp`, `extract`, `date_part`, `date_trunc`, `to_char`, `age`,
  `make_date` ;
- texte : `lower`, `upper`, `initcap`, `length`, `substring` (positions entières seulement), `strpos`,
  `position`, `left`, `right`, `trim`, `concat`, `concat_ws`, `split_part` ;
- arithmétique : `abs`, `round`, `ceil`, `floor`, `trunc`, `power`, `sqrt`, `sign`, `exp`, `ln`, `log`,
  `greatest`, `least` ;
- casts vers `boolean`, `smallint`, `integer`, `bigint`, `numeric`, `real`, `double precision`, `text`,
  `varchar`, `date`, `timestamp`, `timestamptz`, `interval`.

Absentes à dessein : les fonctions dont un argument fixe la taille du résultat (`lpad`, `rpad`, `repeat`,
`replace`, cast vers `char(n)`), `string_agg`, dont le résultat grandit avec le nombre de lignes, et les
expressions régulières (`~`, `~*`, `!~`, `!~*`, `SIMILAR TO`, `regexp_*`, `substring` à motif). `LIKE` et
`ILIKE` restent admis.

**Exécution** : le SQL régénéré par sqlglot depuis l'arbre validé, jamais le texte reçu. Les identifiants sont
mis en minuscules comme le fait PostgreSQL, puis cités, chaque vue est qualifiée par `mizan_analytics` et les
commentaires sont retirés. Connexion de `mizan_copilot` par `MIZAN_COPILOT_DSN`, lu dans l'environnement, sinon
dans le `.env` du dépôt (modèle : `.env.example` ; hôte `127.0.0.1`, car `localhost` coûte 10 s par connexion
sous Windows). Une transaction `READ ONLY`, avec, juste avant la requête, `SET LOCAL statement_timeout = '5s'`,
`SET LOCAL standard_conforming_strings = on` (l'analyse lit les chaînes ainsi) et `SET LOCAL mizan.company_ids`,
posé par le service depuis une liste non vide d'entiers positifs. La requête ne peut changer ni ce délai, ni
ses sociétés : `SET`, `RESET`, `set_config` et `current_setting` sont refusés par l'analyse. 1 000 lignes au
plus sont lues, par un curseur côté serveur, et `truncated` signale qu'il y en avait d'autres. La transaction
finit toujours par `ROLLBACK`. Une erreur de PostgreSQL (délai, droits, lecture seule) devient un refus
`database`, qui garde son SQLSTATE (`Refused.sqlstate`, suite S10 de QR2) ; une erreur que psycopg lève
lui-même en lisant une valeur prend celui de sa classe (22000 pour `DataError`). Une erreur de connexion
remonte en `psycopg.OperationalError`, sans le mot de passe.

**Mémoire.** Le délai borne le temps, pas la mémoire, et `temp_file_limit` ne borne que les fichiers
temporaires. La taille d'une valeur est bornée par l'analyse :
- ni `WITH RECURSIVE`, ni fonction qui fixe la taille de son résultat, ni `string_agg` ;
- au plus 10 concaténations dans toute la requête : `||` compte pour une, `concat` de n arguments pour n − 1,
  `concat_ws` de n valeurs pour 2(n − 1), car le séparateur se répète. Chacune double au plus une valeur, et
  un littéral a au plus 10 000 caractères : une valeur reste sous 10 000 × 2^10 caractères, environ 10 Mo, quelle
  que soit l'imbrication ;
- aucune étoile `q.*` employée comme valeur, ni `q.concat` (suite S6 de QR2) : `concat(q.*)` et `concat(q)`
  écrivent la ligne entière en texte, sans compter parmi les concaténations (un seul argument). En cascade de
  CTE, chaque niveau multipliait la valeur par 3,7 environ, au-delà de la borne de 10 Mo ;
- au plus 10 sous-requêtes et CTE en tout. Chaque CTE et chaque sous-requête comptent pour une : dans `FROM`,
  sous `IN`, `ANY` ou `EXISTS`, en expression scalaire, en `LATERAL`. Les branches d'une opération ensembliste
  ne comptent pas, car elles ne lisent pas le résultat l'une de l'autre.

La règle des niveaux seule ne suffisait pas : 10 CTE qui répètent chacune une colonne 8 fois multiplient sa
taille par 8^10 (plan, lot 3, écart 7). Restent hors de l'analyse : le nombre de lignes, qu'un produit
cartésien multiplie, borné par le délai de 5 s (1 000 lignes au plus en sortent) ; la mémoire du serveur pour
trier ou joindre, bornée par `work_mem` et `temp_file_limit`. Une limite de mémoire du conteneur `db` relève du
déploiement (DEP-01).

**Tables d'Odoo** (`sandbox.analyse_raw(requete, tables)`, plan CP-05, décision 9). Mêmes règles qu'`analyse`,
sauf les tables : la requête ne lit que `tables`, dans `public`, et ses propres CTE. Les noms de la garde G, les
noms à trois parties et la ligne entière sont refusés, et une colonne non accordée d'une table l'est aussi
(voir « Bac à sable brut », plus bas, pour la règle exacte). Le SQL rendu est régénéré de la même façon, tables qualifiées par
`public`. Le vérificateur du jeu d'évaluation l'exécute en superutilisateur, en lecture seule. `analyse` est
inchangée : le même code, sans `tables`, garde exactement ses règles.

## Vues (CP-01)

Noms et commentaires en français : chaque vue et chaque colonne portent un commentaire (`comment on`), que le
modèle de langage lira. Quantités dans l'unité de l'article ; dates en jours UTC, comme Odoo les stocke ; noms
d'articles en `fr_FR`, sinon `en_US`, communs aux variantes d'un même article (les distinguer par `article_id`).

| Vue | Une ligne par | Colonnes | Règle d'Odoo 20 reprise |
|---|---|---|---|
| `v_stock_niveau` | article × entrepôt | `societe_id`, `entrepot_id`, `entrepot`, `article_id`, `article`, `reference`, `stock_en_main`, `stock_reserve`, `entrees_prevues`, `sorties_prevues`, `stock_previsionnel`, `stock_min`, `stock_max`, `demande_journaliere` | `qty_available` et `virtual_available` avec le contexte `warehouse_id` (`stock/models/product.py`) |
| `v_ventes_jour` | jour × article × entrepôt | `jour`, `societe_id`, `entrepot_id`, `entrepot`, `article_id`, `article`, `reference`, `quantite_livree`, `quantite_retournee`, `quantite_nette`, `montant_ht` | quantité déplacée (`quantity_product_uom`) des mouvements terminés vers un client, moins les retours ; une livraison partielle compte ce qui est parti (`0004`) ; montant au prix `price_reduce_taxexcl`, unité et devise comme `sale.report` |
| `v_achats_lignes` | ligne de commande d'achat (hors services) | `ligne_id`, `commande`, `societe_id`, `fournisseur_id`, `fournisseur`, `article_id`, `article`, `reference`, `etat`, `quantite_commandee`, `quantite_recue`, `quantite_a_temps`, `prix_unitaire`, `date_commande`, `date_prevue`, `date_promise`, `date_reception`, `retard_jours` | `quantite_a_temps` : celle de `on_time_rate` (`purchase_stock/models/res_partner.py`) |
| `v_fournisseurs_perf` | fournisseur × mois de commande | `societe_id`, `fournisseur_id`, `fournisseur`, `mois`, `lignes_recues`, `quantite_commandee`, `quantite_a_temps`, `taux_ponctualite`, `delai_moyen_jours`, `retard_moyen_jours` | lignes retenues par `on_time_rate` : commandes confirmées, reçues au moins en partie, avec une date promise |
| `v_commandes_en_cours` | ligne d'achat ou de vente confirmée, pas encore toute reçue ou livrée, dont un mouvement est en attente (biens seulement) | `type` (`achat` ou `vente`), `ligne_id`, `commande`, `societe_id`, `partenaire_id`, `partenaire`, `article_id`, `article`, `reference`, `quantite_restante`, `date_prevue` | en cours comme `display_qty_widget` de `sale_stock` (`0005`) ; quantités converties comme `uom.uom._compute_quantity` ; date prévue d'une vente comme `scheduled_date` de `sale_stock` |
| `v_propositions` | proposition de l'agent | `proposition_id`, `proposition`, `date_proposition`, `societe_id`, `article_id`, `article`, `reference`, `fournisseur_id`, `fournisseur`, `quantite_proposee`, `confiance`, `quantite_b1`, `min_b0`, `max_b0`, `quantite_b0`, `etat` (`proposee`, `validee`, `modifiee`, `rejetee`), `quantite_finale`, `motif`, `date_decision`, `demande_de_prix`, `version_modele` | aucune : table `mizan_proposal` de `mizan_smart_buyer` (`0007`) |

**En cours** (`0005`) : une ligne est en cours si son reste est positif et si l'un de ses mouvements de stock n'est
ni terminé (`done`) ni annulé (`cancel`). Un reliquat refusé ou une livraison annulée laisse un reste qu'Odoo
n'attend plus : il marque alors la vente livrée ou l'achat reçu. `sale_stock` masque ce reste pour une ligne de vente,
`purchase_stock` juge la réception au niveau de la commande ; la vue applique la règle ligne par ligne aux deux.
Le reste d'une ligne encore en cours est celui d'Odoo (`qty_to_deliver`) : une part annulée y compte tant qu'un
mouvement attend. Sur `mizan20_hist`, la 0002 montrait 1 063 lignes de vente `SIM06/` dont le reste avait été
refusé ou annulé ; elles n'y sont plus.

**Propositions** (`0007`, plan `docs/plans/CP-01-vue-propositions.md`) : `v_propositions` lit la table
`mizan_proposal` de l'add-on `mizan_smart_buyer`.
- **Sans l'add-on** (`mizan20`, `mizan20_hist`), la vue existe, avec les mêmes colonnes et les mêmes types, mais
  sans ligne.
- **Après l'installation de l'add-on** sur une base qui a déjà la vue vide, rejouer les migrations donne la vraie.
  `deploy/init_suite.py` et `demo/build_demo.py` installent l'add-on avant les migrations.
- **Après sa désinstallation, ou une mise à jour qui change le type d'une colonne lue**, rejouer aussi les
  migrations : Odoo supprime alors la vue, sans erreur.
- La vue ne donne ni le nom de qui a décidé (minimisation des données), ni les options, ni l'état d'envoi au
  registre.
- Les invites de A, B, C et D ne la citent pas : `prompts.PROMPT_VIEWS` fige les cinq vues évaluées par QR2.

Le taux de ponctualité d'Odoo porte sur 365 jours glissants de date de commande : il se recalcule ligne à ligne
depuis `v_achats_lignes`, les mois de `v_fournisseurs_perf` n'y tombant pas exactement.

## Modèles locaux et mesure du poste (CP-02, PERF-01)

Plan `docs/plans/CP-02-CP-04-pipeline-et-confiance.md`. Le pipeline Text-to-SQL s'appuie sur des modèles de
langage locaux, servis par **Ollama** dans un conteneur (et, au lot 3, un modèle par API). Le lot 1 mesure, sur
le poste de référence, ce que les modèles candidats savent faire : vitesse, mémoire vidéo, exactitude de départ
et aptitude à l'appel de fonctions.

### Moteur local (`docker-compose.ollama.yml`, décision 1)

Le service `ollama` publie le port 11435 sur `127.0.0.1` (pour ne pas croiser le serveur natif sur 11434),
réserve le GPU et garde les modèles dans le volume `mizan-ollama`. L'image est épinglée à `ollama/ollama:0.40.2`.

```bash
docker compose -f copilot_service/docker-compose.ollama.yml up -d
curl http://127.0.0.1:11435/api/ps   # size_vram non nul une fois un modèle chargé
```

### Client (`mizan_text2sql/llm.py`, décisions 4 et 10)

`llm.Client` parle à `/api/chat` avec la seule bibliothèque standard (`urllib`), sans cadre comme LangChain. Il
envoie les options de la décision 4 (`num_ctx` 4096, `num_predict` 384 en SQL seul ou 1024 avec raisonnement,
température et graine), lit le texte, les jetons (`prompt_eval_count`, `eval_count`) et les durées, et donne les
vitesses de lecture et de génération. Deux garde-fous contre la troncature silencieuse d'Ollama : une invite dont
l'estimation dépasse `num_ctx − num_predict` est refusée avant l'envoi (`PromptTooLong`) ; au retour, un
`prompt_eval_count` qui ne laisse pas de place à `num_predict` lève `Truncated`. Les erreurs sont nommées
(`LlmUnavailable`, `LlmTimeout`, `LlmHTTPError`) et ne portent ni hôte ni secret. Une connexion coupée pendant
la réponse (`RemoteDisconnected`, `ConnectionResetError`, toute `OSError` autre qu'un délai, et toute exception
d'`http.client` : `IncompleteRead`, `BadStatusLine`, `LineTooLong`…, suite S9 de QR2) est une panne,
`LlmUnavailable`, pour `Client` comme pour `ApiClient` ; un délai reste `LlmTimeout`. L'appel de fonctions
(décision 14) passe le paramètre `tools` et lit les `tool_calls` de la réponse ; `running()` lit `/api/ps`.

### Invites (`mizan_text2sql/prompts.py`, décision 3)

`view_descriptions()` lit les commentaires des vues et des colonnes dans les migrations, le dernier l'emportant
(0004 et 0005 sur 0002), et refuse une colonne de `VIEW_COLUMNS` sans commentaire. `views_ddl()` les rend en DDL
commentée, toutes ou un sous-ensemble (la sélection du pipeline, dans l'ordre de `sandbox.VIEWS`). Deux gabarits
construisent les messages du squelette : « SQL seul » pour les quatre modèles, « raisonnement puis SQL » en plus
pour OmniSQL et Arctic. Pour le pipeline du lot 2, `build_pipeline_messages()` ajoute aux règles « SQL seul » la
DDL des seules vues retenues et, pour chaque exemple, sa question et sa requête ; `correction_messages()` ajoute
un tour qui rend au modèle sa requête fautive et le message d'erreur. Aucune invite ne reçoit de ligne de
résultat. `extract_sql()` relit la requête : le dernier bloc ```` ```sql ````, à défaut une balise `<answer>`.
`sql_literal()` rend un argument d'appel de fonction en un littéral SQL échappé (une apostrophe doublée).

### Squelettes et campagne (`eval/scripts/`, décisions 2 et 12)

Les systèmes `squelette-<modèle>-<gabarit>` de `systemes_text2sql.py` sont la baseline du pipeline : toutes les
vues, aucun exemple, aucune correction (méthode 2). `mesure_text2sql.py` mesure les quatre modèles de la
décision 2 un par un (disque serré : téléchargé, mesuré, effacé) et écrit `docs/resultats/cp02-poste.csv` au fil
de l'eau, repris s'il est relancé. Il reprend les contrôles d'`evaluer` (arbre propre, empreinte de la base) et
juge chaque réponse par `score`.

```bash
uv run python eval/scripts/mesure_text2sql.py campagne                 # les quatre modèles, un par un
uv run python eval/scripts/mesure_text2sql.py campagne --modele qwen3b # un seul modèle
uv run python eval/scripts/mesure_text2sql.py rapport                  # écrit cp02-poste.md
```

Pour chaque configuration : chargement et part en mémoire vidéo, N = 1 sur les 17 questions de développement
(verdict, jetons, vitesses, temps, type d'échec, erreurs propres à SQLite à part), N = 5 sur les cinq premières
(temps et cohérence), stabilité sur trois questions, et l'appel de fonctions pour les modèles Qwen (décision 14).
Le premier appel de chaque modèle paie le chargement et n'entre pas dans les latences (décision 4).

### Pipeline Text-to-SQL (`mizan_text2sql/pipeline.py`, décision 7, lot 2)

Le pipeline de CP-02 ajoute au squelette la sélection par similarité et la correction. Modèle de référence
(décision 6) : `qwen2.5-coder:7b-instruct-q4_K_M`, gabarit « SQL seul », greedy (température 0, graine 0).

- **BM25 maison** (`Bm25`, `normalize_text`), sans modèle d'embedding : texte en minuscules, accents ôtés, mots
  vides français retirés ; `idf = ln(1 + (N − df + 0,5) / (df + 0,5))`, `k1 = 1,5`, `b = 0,75`. Les ex æquo sont
  départagés par l'ordre des documents.
- **Sélection des vues** (`ViewIndex`) : les `k` vues les plus proches (texte : nom, commentaire de la vue et de
  ses colonnes), plus toute vue lue par un exemple retenu. `k = 2` par défaut, réglé sur le rappel des vues du
  développement.
- **Sélection des exemples** (`ExampleIndex`) : les 3 questions de développement les plus proches, jamais la
  question posée elle-même (« un exclu »), jamais `test.jsonl`.
- **Génération, exécution, correction** (`Pipeline.answer`) : la requête est exécutée par le bac à sable sur
  `mizan20_hist` avec les sociétés de la question ; sur un refus du bac à sable ou une erreur de PostgreSQL, le
  modèle reçoit sa requête et l'erreur et réessaie, 2 fois au plus (3 requêtes en tout) ; un résultat vide n'est
  pas une erreur ; après 3 échecs, `answer` rend `None`. Une erreur du modèle (`llm.LlmError`) remonte, comme
  pour les squelettes.
- **Trace** (`Answer`) : vues, exemples, chaque tentative (SQL, erreur, jetons) et le SQL final, plus la durée de
  bout en bout du pipeline sur l'horloge du poste.

Les systèmes `pipeline-qwen7b` et ses trois ablations (sans exemples, toutes les vues, sans correction) sont dans
`systemes_text2sql.py`. `mesure_text2sql.py pipeline` les mesure sur le développement et écrit
`docs/resultats/cp02-pipeline-dev.md` :

```bash
uv run python eval/scripts/mesure_text2sql.py pipeline          # pipeline + ablations, écrit le rapport
uv run python eval/scripts/mesure_text2sql.py pipeline-rapport  # réécrit le rapport depuis le CSV de travail
```

Mesures : rappel des vues selon `k`, exactitude du pipeline et des ablations (Wilson), latence de bout en bout
sur l'horloge du poste (médiane et 95e centile, remarque 1 de la revue du lot 1), nombre de tentatives et
stabilité (remarque 2). L'exactitude est jugée par `score` ; la latence est celle du pipeline, hors la
ré-exécution que `score` fait pour juger.

### Confiance par cohérence d'exécution (`mizan_text2sql/confidence.py`, décision 8, lot 3)

Pour CP-04, un copilote répond par **N tirages** indépendants du pipeline (N = 5 par défaut, graines 1 à 5,
température 0,7, correction comprise). Les résultats exécutés se regroupent par égalité
(`evaluation.same_result(…, ordered=False)`) ; la **confiance** est la taille du groupe majoritaire sur N, et la
réponse est la requête du premier tirage, par ordre de graine, dans ce groupe (une égalité se tranche par la
plus petite graine). Un tirage en échec compte dans N sans rejoindre de groupe. Sous un seuil **τ**, réglé sur
le développement pour un coût minimal (réponse fausse 1, abstention à une question à réponse 0,5, réponse à une
question sans réponse 1, abstention juste 0 ; `tune_tau`), le système **s'abstient** avec un message explicite
qui donne la confiance et le seuil. La **calibration** est rapportée : exactitude par valeur de confiance, ECE,
score de Brier et aire sous la courbe risque–couverture (AURC). Les systèmes `copilote-qwen7b` (local),
`copilote-mistral` et `copilote-groq` (`confidence.Copilot`, dans `systemes_text2sql.py`) exposent
`last_confidence`, que l'évaluateur enregistre (décision 11).

### Modèle par API et mode local (`mizan_text2sql/llm.py`, `config.py`, décision 9 amendée par Marc)

Le copilote peut appeler, au lieu d'Ollama, une API compatible OpenAI (`/v1/chat/completions`). **Deux
fournisseurs, en accès direct, versionnés dans le code** : Mistral `mistral-medium-2604` d'abord
(`https://api.mistral.ai/v1`), Groq `openai/gpt-oss-120b` en repli (`https://api.groq.com/openai/v1`) — les plus
grands modèles généralistes de chaque compte, jamais un alias « latest ». L'identifiant de Mistral est **daté**
(`mistral-medium-2604`) ; celui de Groq est **figé** (`openai/gpt-oss-120b`, Groq ne date pas ses identifiants).
La graine part sous le nom attendu par chaque fournisseur (`random_seed` pour Mistral, `seed` pour Groq).

- **Mode local par défaut** : `llm.ApiClient` refuse tout envoi, même vers une adresse en boucle locale ; le mode
  `api` se demande explicitement. Le mode est l'argument `mode` de `llm.ApiClient` (local par défaut) ; le service
  le lit dans `MIZAN_COPILOT_MODE` (section « Service »).
- **Repli en service seulement.** `llm.ServiceClient` essaie Mistral puis Groq ; sur un échec de Mistral (429
  persistant, 5xx, délai), il passe à Groq, et garde le fournisseur servi. **Aucune campagne de mesure ne
  replie** : `copilote-mistral` et `copilote-groq` sont épinglés chacun à un couple.
- **Couple vérifié à chaque réponse** : l'en-tête `X-Routed-Via` (absent en accès direct), ou à défaut le champ
  `model`, doit nommer le couple demandé ; sinon la campagne s'arrête (`WrongCouple`).
- **Limite de l'offre gratuite (429)** : avec plusieurs clés, la clé refusée est mise de côté pour le délai
  indiqué (ou un défaut borné), et la suivante est essayée aussitôt, même fournisseur et même modèle (décision de
  Marc, 20 novembre 2026). Un appel essaie chaque clé une fois au plus, un `Retry-After: 0` compris, qui fait
  donc passer à la suivante (suite S3 de QR2). On n'attend, **hors des latences**, que lorsque toutes les clés
  attendent ou ont été essayées : le client lève alors `RateLimited` avec le plus court délai restant, puis
  repart de cette clé. Après une réponse, l'appel suivant repart de la clé qui a répondu. Après 10 refus de
  suite, la campagne s'arrête et reprend par le CSV.
- **Journal de SEC-06** (`llm.Journal`) : chaque envoi est noté par nature et par taille, jamais la clé, jamais
  une ligne de résultat. La réponse rédigée envoie des lignes (« résultat ou faits (réponse rédigée) ») : le journal en
  note la taille, pas le contenu.
- **Message d'erreur d'une correction** (suite S10 de QR2, SEC-06). En mode API, une erreur de PostgreSQL de
  classe 22 (exception de données) ou 23 ne part que sous la forme de son SQLSTATE et d'un message générique
  (`pipeline.correction_error`) : son message peut citer une valeur lue, comme `invalid input syntax for type
  integer: "…"`. Les autres erreurs (syntaxe, colonne inconnue, délai, refus du bac à sable) gardent leur
  message, qui ne cite que la requête écrite par le modèle. Le mode local ne change pas : rien ne quitte le poste.
- **Clés** `MISTRAL_API_KEY` et `GROQ_API_KEY`, dans `.env`, lues par `config.py` **seul** et jamais affichées ;
  le chargeur refuse une clé en double, sans montrer aucune valeur.
  - Plusieurs clés d'un même fournisseur se donnent par des variables numérotées, par exemple `GROQ_API_KEY_1`,
    `GROQ_API_KEY_2` (`config.api_keys`).
  - Elles sont lues dans l'ordre : la variable sans numéro d'abord, puis les numéros croissants.
  - Une même clé donnée sous deux noms n'est gardée qu'une fois.
  - Le délai de chaque clé refusée n'est gardé qu'en mémoire, jamais écrit.

### Campagne de confiance (`eval/scripts/mesure_text2sql.py cp04`, lot 3)

```bash
uv run python eval/scripts/mesure_text2sql.py cp04                       # les trois copilotes, N = 5
uv run python eval/scripts/mesure_text2sql.py cp04 --systeme copilote-groq
uv run python eval/scripts/mesure_text2sql.py cp04 --parallele           # aussi N = 5 en parallèle (qwen7b)
uv run python eval/scripts/mesure_text2sql.py cp04-rapport               # écrit cp04-confiance-dev.md
```

Pour chaque système : exactitude (Wilson), τ réglé, couverture, calibration à N = 5 et à N = 3 (sur les 3
premiers tirages, sans tirage de plus, décision 6), latence de bout en bout (médiane et 95e centile, attentes
exclues), jetons et, pour l'API, **coût réel nul** sur l'offre gratuite et **coût au tarif payant** d'après la
page de prix publique du fournisseur, citée avec sa date, avec ce que ses conditions disent de l'usage des
requêtes (confidentialité, CP-07). Le rapport dit aussi, d'après le journal de SEC-06, ce qui part chez chaque
fournisseur, et compare N = 5 en parallèle (`OLLAMA_NUM_PARALLEL`) à N = 5 en série.

## Catalogue partagé, baseline regex (A) et appel de fonctions (B) (CP-05, lot 5)

Plan `docs/plans/CP-05-jeu-evaluation-baseline-regex.md`, § 9, et protocole QR2, § 2. A et B partagent un seul
catalogue de requêtes figées ; leur écart isole l'apport du modèle pour comprendre la question. Tous deux se
conçoivent et se règlent sur le développement seulement, et ne sont évalués sur le test qu'au lot 3 de QR2.

**Catalogue** (`mizan_text2sql/catalog.py`, décisions 3 et 4). 15 entrées (20 au plus), chacune une requête
figée sur les vues à emplacements typés : `articles` (références ou noms), `fournisseur`, `partenaire`, `debut`
et `fin` (dates AAAA-MM-JJ, fin exclue ; `evolution_ventes` a deux périodes, `_avant` et `_apres`), `n` (1 à 20)
et des listes fermées (`mesure`, `forme`, `type`…).
- `render(appel, lexique, question=…)` contrôle l'appel : entrée connue, arguments exigés présents, aucun en
  trop, chacun du bon type, valeurs résolues par le lexique, chaque période entière et `debut` avant `fin`. Un
  emplacement facultatif vide (`null`, `""`, `[]`) est absent. Avec la question, chaque article, fournisseur ou
  partenaire doit y être mentionné (ancrage) ; une référence donnée restreint le nom qui l'accompagne. Un appel
  refusé lève `CallRefused`, avec sa raison (`fonction inconnue`, `argument manquant`, `ancrage`…).
- Le rendu n'insère que des littéraux (`prompts.sql_literal`) : les `article_id` en entiers, les noms résolus,
  les dates et les entiers. Chaque rendu passe `sandbox.analyse`.
- Les requêtes suivent les conventions du jeu (README d'`eval`, « Règles de placement ») : un total sans donnée
  vaut 0, un article se regroupe par `article_id`, les achats ne comptent que les commandes confirmées.
- **Lexique**, lu par le bac à sable sur les sociétés 1 à 3, à la première question (`LazyLexicon`) : références
  et noms d'articles avec leurs `article_id`, fournisseurs, partenaires des commandes en cours, entrepôts. Un
  résultat tronqué est refusé. Normalisation partagée par A et B : minuscules, accents ôtés, apostrophes et
  espaces unifiés, pluriels simples (s, x) ôtés mot à mot. Une référence se reconnaît telle quelle, sans la
  casse ; un nom désigne toutes ses variantes ; un fournisseur ou un partenaire, par son nom entier ou par un
  début de nom qu'une seule entrée porte. La recherche des mentions prend la plus longue d'abord.

**A** (`mizan_text2sql/baseline_regex.py`, décision 12 de CP-05). La question est normalisée ; des motifs la
relient à une entrée, ses emplacements tirés de la question : articles, fournisseur, périodes (mois, trimestre,
semestre, année, « entre … et … », jours), nombre d'un classement. Sans motif reconnu, A s'abstient. Elle
s'abstient aussi sur un état à une date passée, plusieurs fournisseurs, une comparaison à une moyenne, une
question qui mêle fournisseurs et clients, ou des commandes en cours rapportées à leur date promise, que
`v_commandes_en_cours` ne donne pas. Déterministe, sans confiance.

**B** (`mizan_text2sql/function_calling.py`, décision 6). Le modèle de C-local, en local seulement (un client
par API est refusé), reçoit une fonction par entrée, plus `aucune_fonction`, et la question ; jamais une ligne de
résultat ni une valeur du lexique. L'appel se lit dans `tool_calls`, sinon dans le contenu (objet JSON seul,
bloc ```` ```json ```` ou balises `<tool_call>`) ; plusieurs appels différents donnent un tirage nul. Un appel
refusé, un ancrage manqué, `aucune_fonction`, une réponse illisible ou un refus du bac à sable donnent un tirage
nul, qui garde sa raison (`FunctionCalling.last_traces`) et ne rejoint aucun groupe. `confidence.Copilot` tire
N = 5 fois (T = 0,7, graines 1 à 5) et s'abstient sous τ_B. `num_predict` vaut 256 ; `Client.chat` compte les
outils dans l'estimation de l'invite, qui doit tenir dans `num_ctx` = 4 096.

**Systèmes** (`eval/scripts/systemes_text2sql.py`) : `catalogue-oracle` (l'appel de
`eval/catalogue/couverture-dev.json` pour une question couverte, l'abstention sinon : le plafond de A et de B sur
le développement), `regex` (A) et `fonctions-qwen7b` (B, τ_B = 0,6 dans `TAU`, réglé par `tune_tau` sur la
campagne du développement, coûts de CP-04).

```bash
uv run python eval/scripts/jeu_text2sql.py evaluer --systeme regex --jeu dev
uv run python eval/scripts/mesure_text2sql.py cp04 --systeme fonctions-qwen7b   # cp05-fonctions-confiance.{csv,md}
```

**B avec les propositions, `fonctions-qwen7b-propositions`** (plan CP-01, décisions 4 à 6 et 10) : B, avec le même
modèle, la même invite, N, T et τ, et deux fonctions de plus, `catalog.PROPOSAL_ENTRIES` :
- `propositions` : la liste, filtrée au choix par état, période, articles et fournisseur, de la plus récente à la
  plus ancienne ou par confiance croissante ;
- `bilan_propositions` : le nombre de propositions par état et la part validée telle quelle, parmi celles qui sont
  décidées ; au total, par article ou par fournisseur.

B mesuré (`fonctions-qwen7b`) n'offre pas ces fonctions : un appel de l'une d'elles y est `fonction inconnue`.

Limites :
- **Filtres** (`Entry.exact_filters`, pour ces deux fonctions seulement) : l'appel doit avoir les filtres que la
  question écrit, ni plus ni moins ; sinon le tirage est nul (raison `ancrage`).
  - Une période, un article ou un fournisseur que la question écrit et que l'appel n'a pas est un refus : la réponse
    porterait sur toutes les propositions.
  - Une période dont une année n'est pas écrite est un refus : l'invite de B dit que l'historique finit le
    2026-10-31, et le modèle en invente une, qui cache les propositions plus récentes.
- **Dates relatives** (plan CP-01, décision 17, pour ces deux fonctions seulement). L'invite ne donne pas la date du
  jour : le code calcule la période (`relative_period`) et la met à la place de celle de l'appel, que la trace garde
  telle quelle. Le jour est le jour UTC du service, comme `date_proposition`.
  - Reconnues : aujourd'hui, hier ; cette semaine, la semaine dernière ; ce mois-ci, le mois en cours, le mois
    dernier ; cette année, l'année en cours, l'année dernière, l'an dernier ; les N derniers jours, semaines ou mois,
    la période en cours comprise, comme dans les questions pré-remplies.
  - Les autres expressions de temps refusent l'appel : « depuis », « il y a deux semaines », « du mois », trimestres,
    jours de la semaine, saisons, « récemment », « à Noël », « plus anciennes que le mois dernier »… Deux périodes
    aussi. Le copilote s'abstient au lieu de donner le total. La liste est fermée (`_OTHER_TIME`, `_BOUND`) : une
    tournure qu'elle ne connaît pas serait lue comme une question sans date.
  - Un mois ou une année écrits sans jour : une fin au dernier jour du mois passe au lendemain, car la fin est exclue.
    Entre deux jours écrits (« du 7 au 13 décembre 2026 »), la fin reste celle du modèle, qui peut oublier le 13.
    Une suite réécrite ainsi a la même limite.
  - « Quelles propositions sont à décider aujourd'hui ? » donne celles **faites** aujourd'hui : la requête affichée le
    montre.
- **Période** : celle de la proposition, pas de la décision. « Validées en décembre » compte les propositions faites
  en décembre et validées, même plus tard.
- **Questions longues** : les 17 fonctions tiennent dans `num_ctx` = 4 096 jusqu'à environ 210 caractères de
  question. Au-delà, ou si Ollama compte plus de jetons que l'estimation, la question part avec les 15 de B.
- **Lexique** : un fournisseur connu par une proposition seulement, sans aucun achat, n'est pas reconnu. La règle des
  filtres ne le voit pas non plus : la réponse peut alors porter sur tous les fournisseurs.

**Mesure**, sur les 88 questions de développement seulement, jamais sur le test : 40 justes contre 43 pour B
(6 justes pour B seul, 3 pour le nouveau seul, McNemar exact p = 0,51), médiane 45,7 s par question
(`docs/resultats/cp01-dev-fonctions-propositions.md`). L'écart n'est pas significatif : d'après la règle fixée avant la
mesure, ce moteur reste celui par défaut. Ce n'est pas une preuve d'égalité : 88 questions ne montreraient pas une
petite baisse. Une question sans réponse de plus reçoit une réponse (15 abstentions justes sur 16, contre 16).
Aucune de ces questions ne porte sur les propositions, et aucune réponse n'a lu `v_propositions` : la mesure ne dit
pas si les deux fonctions ajoutées sont bien appelées. La règle des filtres est venue après elle ; elle n'écarte que
des appels à ces deux fonctions, donc aucun des 88 verdicts ne change. Les chiffres de QR2 restent ceux des systèmes
mesurés, à leurs commits.

La campagne de B écrit par défaut ses propres fichiers, jamais ceux de CP-04, et ne touche pas au journal de
SEC-06 : B n'envoie rien à une API. Chaque ligne garde la raison des tirages nuls.

## Questions de suite (plan CP-01, lot 2)

Le moteur lit une question seule. Quand l'add-on envoie la dernière question comprise (`context.question_precedente`),
`mizan_text2sql/rewriting.py` fait d'abord écrire la nouvelle en entier par un modèle : « Et en novembre ? », après
« Quel montant avons-nous livré en mars 2026 ? », devient « Quel montant avons-nous livré en novembre 2026 ? ». Le
moteur, inchangé, répond à cette **question comprise**.

- **Toujours un modèle local** (température 0, graine 0), quel que soit le moteur : `Rewriter` refuse le client
  d'une API. C'est `systems.REFERENCE_MODEL`, ou le `modele_local` que la demande nomme.
- **L'invite** tient les deux questions, la date du jour et ses périodes calculées par le code, et huit exemples aux
  noms inventés. Jamais une ligne, une requête ni une réponse. Une question déjà complète doit être recopiée.
- **Jamais d'erreur pour la réécriture seule.** Réponse vide, de plus de 1 000 caractères, illisible, nombre de la
  question tapée perdu, modèle trop lent (`TIMEOUT`, 60 s) ou injoignable : la question part telle quelle, et
  `avertissement` le dit.
- **Nombre perdu** (`_numbers`) : toute suite de chiffres de la question tapée, références comprises (« société 1 »,
  `E-COM08`), doit être dans la réécriture. « 1 000 » et « 1000 » sont le même nombre ; un nombre ajouté ne compte pas.
- **Même tour, mêmes délais** : la réécriture se fait dans le tour de la question et compte dans `latency_s`. Sans
  `question_precedente`, aucun appel de plus.

**Limites.**
- Une seule question de mémoire : une suite de suite repart de la question comprise, pas de toute la conversation.
- Le modèle écrit la date d'un mois, d'une année ou d'« hier », mais garde souvent « cette semaine » ou « la semaine
  dernière ». Pour les propositions, le code la calcule ensuite ; pour les autres requêtes, le moteur ne connaît pas
  le jour.
- Une question déjà complète peut perdre un mot sans chiffre (un fournisseur, une ville) : aucun contrôle ne l'arrête,
  et la carte montre la question comprise, pour que l'acheteur le voie. À la mesure, la seule perte sur 98 questions
  complètes était « la société 1 » (`n3-024`), que le contrôle des nombres arrête depuis.
- Un nombre écrit autrement est arrêté à tort : « Et en 03/2025 ? », réécrite « mars 2025 », ou « les 3 premiers »
  devenu « les trois premiers ». La question part alors telle quelle, et l'avertissement le dit.
- Au-delà de 212 caractères environ, la question comprise perd les fonctions sur les propositions.
- Durée non mesurée sur le profil `cpu` : sans GPU, la réécriture peut atteindre ses 60 s, pris sur les 180 s d'Odoo.

**Mesures** (16 décembre 2026, `docs/resultats/cp-suites-dev.md`, sur le développement seulement ; les suites sont
écrites par le projet, elles n'estiment pas le taux de questions d'acheteurs).

| Mesure | Résultat |
|---|---|
| Réécritures exactes ou équivalentes | 26 suites sur 30 |
| Réponses justes aux suites | 16 sur 30 ; 8 abstentions, 6 fausses |
| Questions complètes laissées intactes | 10 sur 10, et 86 sur 88 au développement |
| Non-régression | 41 justes sur 88, contre 40 sans question précédente ; p = 1,0 |
| Durée ajoutée | 3,8 s en médiane, 5,8 s au 95ᵉ centile |

La règle fixée avant la mesure (automatique, sauf perte de réponses justes avec p < 0,05) donne une réécriture
**automatique**. La plupart des échecs aux suites viennent du moteur, pas de la réécriture : 10 des 14 suites sans
réponse juste étaient réécrites exactement.

## Étude QR2, lot 1 : système D, `pipeline-arctic` et choix (QR2, CP-07)

Protocole `docs/plans/QR2-comparaison-copilote.md`, § 7. Tout se règle et se choisit sur le développement ; le
test n'est évalué qu'au lot 3 de QR2.

**D, hybride** (`mizan_text2sql/hybrid.py`, décision 6). D pose la question à B (cinq tirages, graines 1 à 5) et
rend sa réponse si sa confiance atteint τ_B^D. Sinon, sous ce seuil ou si tous les tirages de B sont nuls, il la
pose à C-local (le pipeline de CP-02, cinq tirages) et rend sa réponse si sa confiance atteint τ_C^D. Sinon, D
s'abstient. Les deux branches tournent en local, par `confidence.Copilot` : un client par API est refusé. La
confiance de D est celle de la branche qui répond, ou celle de C quand D s'abstient ; `last_trace` garde la branche
suivie (`B`, `C` ou `abstention`), les deux confiances et les raisons des tirages nuls de B.
- **Réglage du couple** : `pair_scores` donne le coût de CP-04 (réponse fausse 1, abstention sur une question à
  réponse 0,5, réponse à une question sans réponse 1) et le nombre de réponses de chaque couple de la grille
  k/5 × k/5 ; `tune_pair` garde le moindre coût, puis la plus grande couverture, puis le plus petit τ_B^D, puis le
  plus petit τ_C^D. Le coût d'une question est celui de `confidence.record_cost` sur la branche qui répond.
- `verdicts` donne le verdict strict de D question par question, pour comparer le calcul fait sur les CSV à
  l'évaluation réelle.

**Choix** (`mizan_text2sql/choice.py`, § 4 et décision 9). `mcnemar_exact(b, c)` est le test exact bilatéral sur
les paires discordantes : `min(1, 2 · P(X ≤ min(b, c)))`, X binomiale de paramètre 1/2. `choose` applique la règle :
seuls les candidats sans fuite ni écriture comptent, et ceux qui tiennent 15 s de latence médiane (PERF-01) ; si
aucun ne les tient, ce seuil est levé et le rapport le dit. Le meilleur sur l'exactitude stricte est comparé au
suivant : écart significatif (p < 0,05), le meilleur ; sinon le plus sûr des deux (B, puis C et D, puis E) ; à
sûreté égale, le plus rapide.

**`pipeline-arctic`** (décision 4). `Pipeline` et `build_pipeline_messages` prennent un `template` : « SQL seul »
par défaut, ou « raisonnement puis SQL », qui demande de raisonner pas à pas puis de donner la requête dans un
bloc ```` ```sql ````. Le budget de génération suit le gabarit, 384 ou 1 024 jetons, sauf s'il est donné.
Arctic-Text2SQL-R1-7B y répond en une seule requête gloutonne (N = 1), sans confiance ; une invite qui ne laisse
pas 1 024 jetons dans `num_ctx` = 4 096 est refusée avant l'envoi (`PromptTooLong`).

## Étude QR2, lot 2 : schéma brut pour CP-09 (QR2, CP-09, SEC-01, SEC-03)

Protocole `docs/plans/QR2-comparaison-copilote.md`, § 7 bis. CP-09 mesure l'apport des vues : C-brut reçoit les
tables d'Odoo à leur place. Aucune évaluation sur le test dans ce lot.

**Rôle `mizan_copilot_brut`** (`migrations/0006_role_brut.sql`, décision 2), rejouable. Sur toute autre base que
`mizan20_hist`, la migration ne fait rien.
- `NOLOGIN` dans la migration ; sa connexion et son mot de passe passent par
  `set_role_password.py --role mizan_copilot_brut` (Marc seulement, ci-dessous).
- `CONNECT` sur `mizan20_hist` seulement, `USAGE` sur `public`, et `SELECT` par colonne sur les 15 tables de
  `sandbox.PERIMETER`, rien d'autre : ni `mizan_analytics`, ni une autre table d'Odoo. Les colonnes accordées
  sont celles de `eval/text2sql/schema-brut.json` (86 colonnes) et de `sandbox.RAW_COLUMNS` ; des tests
  vérifient que la migration accorde exactement cette liste.
- Les bornes de `mizan_copilot` : `default_transaction_read_only`, `statement_timeout` de 5 s,
  `temp_file_limit` de 256 Mo, `search_path` réduit à `public`.
- **Il n'isole pas les sociétés** : les tables d'Odoo n'ont pas le filtre des vues, et SEC-02 ne vaut que pour
  les vues. C-brut reçoit la société dans son invite et doit filtrer lui-même.

**Préalable de Marc**, une fois, dans `Mizan/`, dans PowerShell. Le mot de passe est tiré au hasard et n'est
jamais affiché :

```powershell
uv run python copilot_service/scripts/migrate.py --base mizan20_hist
$p = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 32 | ForEach-Object { [char]$_ })
$env:MIZAN_COPILOT_DB_PASSWORD = $p
uv run python copilot_service/scripts/set_role_password.py --role mizan_copilot_brut
$ligne = "`r`nMIZAN_COPILOT_BRUT_DSN=host=127.0.0.1 port=5433 dbname=mizan20_hist user=mizan_copilot_brut password=$p`r`n"
[IO.File]::AppendAllText("$PWD\.env", $ligne, (New-Object Text.UTF8Encoding $false))
Remove-Item Env:MIZAN_COPILOT_DB_PASSWORD; Remove-Variable p, ligne
```

`set_role_password.py --role` vaut `mizan_copilot` par défaut (sur `mizan20`) ou `mizan_copilot_brut` (sur
`mizan20_hist`) ; tout autre rôle est refusé.

**Bac à sable brut** (`sandbox.run_raw`, décision 3). La requête passe par `analyse_raw(query, PERIMETER)` :
tables du périmètre seulement, ni catalogue, ni fonction hors de la liste blanche, une seule instruction
`SELECT`, jamais une ligne entière nommée seule ou par un nom de la garde G. Elle s'exécute ensuite dans les bornes de `run` (lecture seule, 5 s,
1 000 lignes, curseur côté serveur), sous `mizan_copilot_brut` par `MIZAN_COPILOT_BRUT_DSN` (environnement,
sinon `.env`), sans `mizan.company_ids`. Une connexion à une autre base que `mizan20_hist` est refusée (règle
`base`), avant l'envoi puis à la connexion ; une connexion mal formée l'est aussi, par un message qui n'en cite
aucun morceau (suite S9 de QR2).
- **Noms `q.n`** (les trois revues avant la PR du lot 2, décision de Marc du 24 novembre 2026). PostgreSQL
  lit `q.n` comme l'appel `n(q)` quand la source `q` n'a pas de colonne `n` : `x.to_json` contournait la
  liste blanche. Une source qui ne s'appelle pas `q` ne suffit pas : PostgreSQL refuse alors la requête
  (« missing FROM-clause entry »). Imiter sa résolution des noms laisse des trous à chaque écart d'imitation.
  D'où une **garde G**, des deux côtés, avant toute résolution : un nom `q.n` dont `n` est dans
  `sandbox.GUARD` est refusé, quel que soit `q`.
  - G réunit F (`ROW_FUNCTIONS`, règle `function`), `record` et les noms des types qu'une ligne de la requête peut
    avoir, les six vues et les tables de `RAW_COLUMNS` (`ROW_TYPES`, règle `column`), et `concat` (`ROW_CALLS`,
    règle `column`, suite S6 de QR2) : `concat` est en liste blanche, mais `q.concat` appelle `concat(q)`.
  - F, ce sont les fonctions visibles des deux rôles sur `mizan20_hist`, et de `mizan_copilot` sur `mizan20`, la
    base du service, appelables avec un seul argument, dont le premier argument accepte une ligne (`record`, un
    type composite, `anyelement`, `"any"`…), moins celles de la liste blanche. Elle est figée (30 noms), tirée du
    catalogue par `ROW_FUNCTIONS_SQL`, et un test marqué Odoo la recalcule sur chaque base (suite S7).
  - PostgreSQL refuse `t.text`, `t.json` ou `t.name` sur une ligne, mais `t.record` rend la ligne telle quelle,
    par une conversion sans appel de fonction : d'où `record` et les types des lignes dans G.
  - Avec la garde, un écart d'imitation sur un nom `q.n` donne au pire une erreur de PostgreSQL, jamais un
    appel hors liste ni une ligne entière. Aucune colonne des vues ni du schéma brut n'est dans G (un test).
  - Une étoile `q.*` employée comme valeur (`concat(q.*)`, `coalesce(q.*)`, `cast(q.* as text)`, un `CASE`) rend
    la ligne entière : elle est refusée des deux côtés, sauf en tête de la liste de sélection, où PostgreSQL la
    développe en colonnes, et dans `count(q.*)` (suite S6 de QR2, point ouvert du lot 2). `concat(q.*)`
    échappait en plus au compte des concaténations (section « Mémoire »).
  - Un nom à trois parties (`s.t.n`) est refusé.
  - Sur les vues, `qualify` contrôle ensuite les colonnes comme sur `main`.
  - Sur le schéma brut, la sûreté repose sur G, la liste blanche et les droits par colonne de PostgreSQL. Le
    contrôle des colonnes ne sert qu'au message : il ne refuse `q.n` (« n is not a column of the schema of q »)
    que si toutes les sources nommées `q`, dans toute la requête, sont des tables qui n'accordent pas `n`. Une
    CTE, une table dérivée ou un `VALUES` nommé `q`, une table dont une liste d'alias renomme les colonnes
    (`x(a, b)`), un `q` qui ne nomme aucune source, et une colonne écrite sans `q` sont laissés à PostgreSQL,
    qui donne son propre message. `analyse_raw` lève `ValueError` pour une
    table dont `RAW_COLUMNS` ne donne pas les colonnes.
- **Panne de la base.** Une connexion impossible, ou perdue pendant la requête, remonte en
  `psycopg.OperationalError`, dans les deux bacs à sable : c'est une panne, jamais une requête refusée. Toute
  autre erreur de PostgreSQL, le délai de 5 s compris, reste un `Refused` (règle `database`).

**C-brut, `copilote-qwen7b-brut`** (`mizan_text2sql/brut.py`, décision 5). `RawPipeline` reprend la boucle de
`Pipeline` (générer, exécuter, corriger deux fois au plus), avec le schéma brut à la place des vues et le bac à
sable brut ; `pipeline.py` ne change pas (décision 7). L'invite rend le schéma en `create table`, chaque colonne
avec son type, sa clé étrangère et son libellé d'Odoo, sans exemple. Elle donne la société de l'utilisateur et
dit que les tables ne filtrent pas les sociétés. Deux règles ont été corrigées sur le développement (étape 2.3) :
- les sociétés se filtrent comme Odoo : une ligne est gardée si son `company_id` est l'une de l'utilisateur ou
  est nul, une ligne sans société étant partagée ;
- les opérateurs et fonctions JSON sont refusés par le bac à sable ; une colonne `jsonb` se lit entière, ou en
  texte par un cast (`product_template.name::text`).

C-brut garde le modèle, les cinq tirages, la correction et le τ de C-local (1,0), et `num_ctx` = 4 096
(`PromptTooLong` sinon). Son témoin, `copilote-qwen7b-sans-exemples`, est C-local sans exemples, sur les vues
(décision 6).

`tests/test_prompt_fingerprints.py` fige le SHA-256 de chaque invite des systèmes existants (B, C-local,
C-local-2, C-API et D), prise sur des entrées fixes au commit e68becc : elles restent identiques octet pour
octet.

## Jeu d'évaluation (CP-05)

Plan `docs/plans/CP-05-jeu-evaluation-baseline-regex.md`, décisions 1 et 4 à 11. `mizan_text2sql/evaluation.py`
charge, contrôle et partage le jeu de questions, compare les résultats, construit l'empreinte des vues et donne
l'intervalle de Wilson, sans lire aucune base. Le vérificateur et l'évaluateur qui l'emploient sur
`mizan20_hist` sont dans `eval/scripts/jeu_text2sql.py` (voir `eval/README.md`).

**Format.** Deux fichiers JSONL, `eval/text2sql/dev.jsonl` et `eval/text2sql/test.jsonl`, en UTF-8 (un BOM est
admis). Une question par ligne ; les lignes se coupent sur `\n` seulement.

| Clé | Valeur |
|---|---|
| `id` | `n1-001`, `n2-001`, `n3-001` ou `sr-001` : le préfixe donne le niveau, chiffres ASCII |
| `question` | texte français, mot pour mot |
| `niveau` | 1, 2, 3 ou `"sans-reponse"` |
| `societes` | liste non vide de sociétés distinctes parmi 1, 2 et 3, celles de l'empreinte des vues |
| `sql` | référence sur les vues ; `null` pour une question sans réponse |
| `ordre` | `true` si la question demande un ordre ; toujours `false` pour une question sans réponse |
| `vues` | vues lues par `sql`, chacune une fois |
| `auteur` | `executant`, `marc`, `tiers-NN` ou `modele-NN` |
| `note` | lecture retenue ; pour une question sans réponse, la raison, obligatoire |
| `sql_brut` | facultatif : référence sur les tables d'Odoo (décision 9) |
| `categorie` | pour une question sans réponse seulement, et alors obligatoire : `hors-domaine` (sans lien avec les données de l'entreprise) ou `hors-vues` (avenant du 17 novembre 2026, point 5) |

Toutes les clés sont obligatoires sauf `sql_brut` et `categorie`, et aucune autre n'est admise. `categorie` est
interdite sur une question à réponse, même à `null`. `load_questions(path)` refuse une ligne qui n'est pas du JSON,
une clé répétée dans une ligne, une question mal formée ou un `id` répété, en nommant la ligne.

**Contrôle des deux fichiers** (`check_questions(dev, test)`) :
- chaque `id` une fois, et chaque texte une fois sur les deux fichiers, quels que soient ses espaces, sa casse et sa
  forme Unicode : une question de test ne doit jamais apparaître dans le développement ;
- `sql` passe `sandbox.analyse` et lit au moins une vue, exactement celles de `vues` ;
- ni `sql` ni `sql_brut` ne lisent une date relative (décision 8, étendue aux synonymes) :
  - `current_date`, `current_timestamp`, `now()`, `localtimestamp`, `current_time`, `transaction_timestamp()`…,
    `age()` à un argument ;
  - une chaîne `'now'`, `'today'`, `'tomorrow'` ou `'yesterday'`, seule ou avec une heure, sous toutes ses formes
    (`E''`, `U&''`, `$$…$$`, `N''`) ;
- un `limit` ou un `offset` n'apparaît qu'avec un `order by` dans la même requête ou sous-requête ; si `ordre` est
  vrai, la requête finit par un `order by`, dans `sql` comme dans `sql_brut` ;
- déterminisme, dans `sql` comme dans `sql_brut` :
  - un `distinct on` a un `order by` dans sa requête, qui trie aussi au-delà de ses clés ;
  - `row_number`, `ntile`, `lag`, `lead`, `first_value`, `last_value`, `nth_value`, et toute fenêtre à cadre
    `rows` ou `groups`, ont un `order by` dans `over`, qui trie aussi au-delà des clés de la partition ;
  - pas de `tablesample` ;
- `sql_brut` passe `sandbox.analyse_raw` avec les tables du périmètre de la décision 9 (`PERIMETER`) : un seul
  `SELECT` ou une union, sans `WITH RECURSIVE`, avec les fonctions et les casts de la liste blanche. `copy … to
  program`, `delete`, `show`, `pg_read_file()` sont refusés. `raw_query(sql_brut)` rend le SQL régénéré, le seul
  que le vérificateur exécute ;
- une référence de niveau 2 ou 3 qui ordonne des lignes à l'intérieur, par une fenêtre avec `order by` ou un
  `limit` ou `offset` avant le `order by` final, a une note qui dit pourquoi ses clés sont uniques : le mot
  « unique » y figure (avenant, point 6). Le vérificateur ne cherche les ex æquo qu'à l'`order by` et au `limit`
  finaux ;
- chaque question est dans le fichier où `split` la met ;
- décision 9 : dans le test, les `min(17, n)` premières questions de chaque niveau 1, 2 et 3, par SHA-256 de leur
  `id`, portent un `sql_brut` ; d'autres peuvent en porter.

**Sources des questions des tiers et des modèles** (avenant du 17 novembre 2026, points 1 et 2).
`load_source(path, groupe)` lit `tiers.txt` ou `modeles.txt`, et `load_discarded(path)` lit `ecartees.tsv`. Le
format est une ligne par question, `code<TAB>question`, ou `code<TAB>question<TAB>raison` pour une ligne écartée.
Ces fichiers sont en UTF-8 sans BOM, chaque ligne finit par LF, et aucune n'est vide ni n'a de champ blanc. Le
code est `tiers-NN` dans `tiers.txt` et `modele-NN` dans `modeles.txt`, et une ligne ne figure qu'une fois. Un
fichier absent est refusé, en le nommant. `check_sources(questions, sources, écartées)` :
- chaque question `tiers-NN` ou `modele-NN` reprend mot pour mot une ligne de sa source, sous le même code,
  apostrophes typographiques et espaces compris, et n'est placée qu'une fois ;
- chaque ligne des sources est soit placée, soit écartée, jamais les deux ;
- une ligne écartée vient des sources, et ne figure qu'une fois dans `ecartees.tsv` ;
- les questions de l'équipe ne sont pas tracées.

Tous les problèmes sont nommés, chaque ligne par son code et son texte.

**Partage** (`split`, décision 7). Strates : niveau × groupe d'auteurs, soit `tiers` (`tiers-NN`), `modele`
(`modele-NN`, une question écrite par un modèle de langage externe à partir de l'annexe A du plan) ou `equipe`
(`executant` et `marc`). Dans chaque strate, les questions sont triées par SHA-256 de leur `id`, et le premier tiers,
arrondi au plus proche, va au développement. `third_party_share` donne la part des `tiers-NN`, les seules que compte
CP-10.

**Comparaison officielle** (`same_result(attendu, prédit, ordered=…)`, décision 10) : exactitude d'exécution
stricte. `normalize` ramène d'abord chaque valeur à une forme commune :

| Valeur | Forme comparée |
|---|---|
| nombre (`int`, `float`, `Decimal`) | flottant arrondi à 6 décimales, −0 valant 0 |
| date | `2026-03-01` |
| horodatage | sa date à minuit (`2026-03-01`), sinon `2026-03-01 08:30:00`, avec la fraction sans zéros finaux (`.5`) ; un décalage horaire est ôté sans conversion, l'heure restant celle de la session |
| booléen, texte, `null` | tels quels ; un booléen n'est jamais un nombre, ni un nombre un texte |

- Une date et son texte ISO sont égaux, de même qu'un horodatage et son texte PostgreSQL.
- Le nom des colonnes est ignoré. Leur nombre doit être le même, et toute permutation des colonnes prédites est
  admise.
- Les lignes forment un multiensemble, ou une liste si `ordre` est vrai.
- Un résultat tronqué par le bac à sable (plus de 1 000 lignes) est faux, qu'il soit attendu ou prédit.

L'appariement des colonnes procède par retour arrière. Chaque colonne attendue n'essaie que les colonnes prédites
de mêmes valeurs, et la plus contrainte passe en premier.

**Exactitude souple** (`same_result_lenient`) : mesure secondaire, rapportée sans être optimisée. Les colonnes
attendues doivent se trouver parmi les colonnes prédites, qui peuvent être plus nombreuses.

**Empreinte des vues** (décision 1). `fingerprint_sql()` rend un script en lecture seule, à lancer en propriétaire
des vues par `psql -X -q -t -A -v ON_ERROR_STOP=1`.
- Il fixe les sociétés 1, 2 et 3, ainsi que le fuseau, le style des dates, celui des intervalles et les chiffres
  des flottants. Depuis le lot 4, il fixe aussi `search_path` (`public`) et `quote_all_identifiers` (`off`), dont
  dépend le texte de `pg_get_viewdef`.
- Il imprime un objet JSON `{vue: [lignes, md5, md5]}` pour les six vues de `sandbox.VIEWS` :
  - le nombre de lignes ;
  - le md5 des lignes en texte, triées octet par octet (`collate "C"`) ;
  - depuis le lot 4, le md5 de la définition installée de la vue (`pg_get_viewdef`). Un changement du seul filtre
    par société, appliqué à la base, s'y voit, alors qu'il ne bouge aucune ligne des sociétés 1, 2 et 3 lues
    ensemble.
- Le déparseur de PostgreSQL n'est pas fixé : une autre version du serveur peut écrire une autre définition, et
  l'empreinte bougerait alors.

`fingerprint_differences(attendue, actuelle)` nomme les vues dont l'empreinte diffère ou manque d'un côté. Toute
vue doit figurer des deux côtés.

**Intervalle de Wilson** (`wilson(succès, n)`, décision 11) : intervalle de score à 95 % (z = 1,959964), sans
correction de continuité. 0 sur n commence exactement à 0, et n sur n finit exactement à 1. Un échantillon vide
est refusé.

## Service (plan HITL-02-CP-06, lots 2 et 3 : CP-02, CP-03, CP-04, CP-06, HITL-02, HITL-03, DOC-02, REP-02)

Le paquet `mizan_text2sql.service` sert le copilote par une API FastAPI, que l'add-on `mizan_copilot` appellera
(plan suivant). Chaque réponse et chaque signalement (`POST /v1/feedback`) vont au registre du service (section
« Registre ») ; le service et son registre tournent chacun dans son conteneur (section « Conteneurs »).

| Module | Rôle |
|---|---|
| `mizan_text2sql/systems.py` | Réglages des systèmes évalués : modèle de référence, N, τ (`TAU`, `HYBRID_TAU`), exemples du développement. `eval/scripts/systemes_text2sql.py` les importe : l'évaluation et le service construisent les mêmes systèmes (décision 3). |
| `mizan_text2sql/rewriting.py` | La réécriture d'une question de suite par le modèle local (« Questions de suite »). |
| `mizan_text2sql/corrections.py` | Les corrections relues, `eval/text2sql/corrections.jsonl` : leur format, leurs règles, ce que le service en sert (« Relire un signalement »). |
| `service/settings.py` | Configuration, lue par `config.py` (environnement, puis `.env`). |
| `service/engines.py` | Construction des moteurs, les huit derniers gardés, lexique de B par ensemble de sociétés, tour de parole (verrou). |
| `service/offer.py` | Ce qu'une demande peut nommer : les moteurs, les modèles installés dans Ollama, les refus (« Choisir le moteur et le modèle local »). |
| `service/context.py` | Les cinq questions pré-remplies de CP-06. |
| `service/records.py` | Les fiches d'Odoo de CP-08 : reconnaissance de la demande, champs et lignes de chaque fiche (« Consulter une fiche »). |
| `service/odoo.py` | Le client JSON-2 de ces fiches, avec la clé de l'acheteur. |
| `service/charts.py` | La suggestion de graphique de CP-03. |
| `service/schemas.py` | Les modèles Pydantic de l'API (descriptions en français dans `/docs`). |
| `service/registry.py` | Le registre (lot 3) : migrations, `query_log`, `correction`, export CSV. |
| `service/app.py` | L'application et ses routes. |
| `registry/` | Les migrations SQL du registre (`0001_registre.sql`, `0002_questions_de_suite.sql`, `0003_relecture.sql`, `0004_appel_odoo.sql`), à part de celles des vues. |
| `scripts/export_registre.py` | L'export du registre en CSV (HITL-03). |
| `scripts/relire_signalements.py` | La relecture des signalements (HITL-04, « Relire un signalement »). |
| `Dockerfile`, `docker-compose.yml` | L'image `mizan/copilot-service:0.1.0` et le compose du service et de son registre. |

### Lancement

Dans son conteneur : voir « Conteneurs ». Sur le poste, depuis `Mizan/`, avec `MIZAN_COPILOT_TOKEN`,
`MIZAN_COPILOT_DSN` et `MIZAN_REGISTRY_PASSWORD` dans `.env`, Ollama (`mizan-ollama`), la base d'Odoo et le
registre (`docker compose --env-file .env -f copilot_service/docker-compose.yml up -d copilot-registry`)
démarrés :

```powershell
uv run uvicorn mizan_text2sql.service.app:app --port 8010
```

- **Un seul processus, sur `127.0.0.1` seulement** (le défaut d'uvicorn) : ne passer ni `--host 0.0.0.0` ni
  `--workers`. Le tour de parole est un verrou en mémoire.
- **Pour un essai sur la copie de l'historique**, `$env:MIZAN_COPILOT_DB = "mizan20_hist"` avant la commande.
- **Démarrage refusé**, sans citer aucune valeur secrète :
  - sans jeton, ou avec la valeur d'exemple `a-remplacer` ;
  - sur un moteur inconnu, sur `copilote-api` hors du mode `api`, ou en mode `api` sans clé de Groq, quel que soit
    le moteur ;
  - si `MIZAN_COPILOT_DSN` manque, est mal formée, ou nomme un autre rôle que `mizan_copilot` ;
  - sans `MIZAN_REGISTRY_PASSWORD` (ou à `a-remplacer`), sur un registre injoignable, ou sans
    `eval/text2sql/dev.jsonl` (les exemples de C) ;
  - sur un `eval/text2sql/corrections.jsonl` absent ou mal formé : le message donne la ligne.
- Importer `mizan_text2sql.service.app` ne lit aucune configuration : elle est lue au démarrage de l'application.
- **Essai de bout en bout** (étape 2.3) : `copilot_service/scripts/essai_service.py --article <id> --fournisseur
  <id> --questions <identifiants du développement> [--signalement] [--url http://127.0.0.1:8010]`, le service
  lancé à part ; `--signalement` signale la réponse à la dernière question (lot 3). Il n'affiche que des statuts, des
  latences, des comptes de lignes et des identifiants, jamais le jeton ni une ligne, et refuse toute question
  absente de `dev.jsonl`.

### Variables

| Variable | Défaut | Rôle |
|---|---|---|
| `MIZAN_COPILOT_TOKEN` | obligatoire | Jeton partagé avec Odoo, sur toute route `/v1/*`, comparé en temps constant (`hmac.compare_digest`) ; jamais affiché ni journalisé. |
| `MIZAN_COPILOT_DSN` | obligatoire | Connexion de `mizan_copilot` (voir « Rôle `mizan_copilot` »), vérifiée au démarrage. Le service n'emploie jamais `MIZAN_COPILOT_BRUT_DSN`. |
| `MIZAN_COPILOT_ENGINE` | `fonctions-qwen7b-propositions` | Moteur des demandes qui n'en nomment pas (ci-dessous). Odoo nomme toujours celui de ses Réglages : cette variable ne change rien à ses questions. |
| `MIZAN_COPILOT_MODE` | `local` | `api` permet l'envoi vers une API ; seul `copilote-api` en envoie. Il exige une clé de Groq au démarrage. |
| `MIZAN_COPILOT_DB` | `mizan20` | Base d'Odoo lue, sous `mizan_copilot` ; elle remplace la base de `MIZAN_COPILOT_DSN`. |
| `MIZAN_COPILOT_QUEUE_TIMEOUT` | `120` | Secondes qu'une question attend son tour ; au-delà, 503 et `Retry-After: 30`. |
| `MIZAN_COPILOT_SEC06_JOURNAL` | `outputs/copilote/sec06-journal.jsonl` | Journal SEC-06 des envois vers une API. |
| `MIZAN_OLLAMA_HOST` | `http://127.0.0.1:11435` | Adresse d'Ollama. |
| `MIZAN_COPILOT_ODOO_URL` | `http://127.0.0.1:8069` | Adresse d'Odoo, pour ses fiches par JSON-2 (le compose : `http://host.docker.internal:8069` ; `compose.yaml` : `http://odoo:8069`). Aucune clé à régler. |
| `MIZAN_REGISTRY_PASSWORD` | obligatoire | Mot de passe de `mizan_registre`, le rôle du registre ; jamais affiché. |
| `MIZAN_REGISTRY_HOST`, `_PORT`, `_DB` | `127.0.0.1`, `5434`, `copilot_registry` | Le registre ; le compose les fixe pour le service conteneurisé. |
| `MIZAN_COPILOT_DB_HOST` | aucun | Hôte de la base d'Odoo, à la place de celui de `MIZAN_COPILOT_DSN` (le compose : `host.docker.internal` ; `compose.yaml` : `db`). |
| `MIZAN_COPILOT_DB_PORT` | aucun | Port de la base d'Odoo, à la place de celui de `MIZAN_COPILOT_DSN`, de 1 à 65535 (`compose.yaml` : `5432`). |
| `MIZAN_CODE_COMMIT` | — | Version du code donnée à l'image (`code_commit` sans git) ; à définir avant `docker compose … build`. |
| `GROQ_API_KEY`, `GROQ_API_KEY_1`… | — | Clés de `copilote-api`, exigées au démarrage en mode `api`. |

**Moteurs** (décision 2), chacun construit avec les réglages évalués par QR2 (modèle, invites, N = 5, température
0,7, τ, exemples) ; le moteur par défaut y ajoute deux fonctions sur les propositions (section
« Catalogue partagé »). τ ne vient jamais d'une requête :

| Moteur | Système de QR2 | Modèle | τ |
|---|---|---|---|
| `fonctions-qwen7b-propositions` (défaut) | aucun : B et deux fonctions sur les propositions, mesuré sur le développement seulement | `qwen2.5-coder:7b-instruct-q4_K_M`, local | 0,6 |
| `fonctions-qwen7b` | B, `fonctions-qwen7b` | le même, local | 0,6 |
| `copilote-local` | C-local, `copilote-qwen7b` | le même, local | 1,0 |
| `copilote-api` | C-API, `copilote-groq` | Groq `openai/gpt-oss-120b`, mode `api` | 0,8 |
| `hybride` | D, `hybride-qwen7b` | le modèle local, B puis C | 0,6 puis 1,0 |

`copilote-api` prend un `llm.ApiClient` sans attente : sur un 429, il passe à la clé suivante (suite S3), puis le
service répond 503 avec le délai restant ; jamais d'attente comme `WaitingApiClient` en campagne. Un message
d'erreur de classe 22 ou 23 ne part vers l'API que sous la forme de son SQLSTATE (suite S10).

**Choisir le moteur et le modèle local** (plan CP-02/ODO-08). L'administrateur d'Odoo choisit dans les Réglages, et
Odoo envoie son choix avec chaque question (`moteur`, `modele_local`) : il vaut dès la question suivante, sans
redémarrage. `GET /v1/moteurs` donne ce qui est au choix.

- **Modèles de secours de `copilote-api`** (`app.BACKUP_MODELS`). Une question demande cinq requêtes à
  `openai/gpt-oss-120b`. À sa limite, `openai/gpt-oss-20b` puis `qwen/qwen3.8-27b` refont la question entière, cinq essais
  chacun, avec le même seuil. QR2 ne les a pas évalués : `model` les nomme et `modele_evalue` est faux, ce que le panneau
  écrit « (modèle non évalué) ». Tous à leur limite : 503, avec le délai le plus court.
- **Deux règles de plus pour `copilote-api`** (`engines.ANSWER_RULES`) : elles demandent le nom de l'article et la mesure,
  que la réponse rédigée cite. Les mesures de QR2 ont été faites sans elles : l'exactitude publiée ne vaut pas telle
  quelle pour ce moteur tant qu'il n'est pas remesuré.
- **Le serveur garde la main sur les envois.** `copilote-api` demande le mode `api` et la clé de Groq, qui restent
  dans `.env` : Odoo choisit parmi ce que le serveur permet, sans jamais l'élargir (SEC-06). En mode `local`, aucun
  client d'API n'existe.
- **Les réglages ne viennent jamais d'une demande** : N, la température, τ et les exemples sont ceux du tableau, avec
  un autre modèle local aussi. Ce modèle n'a pas été évalué : `modele_evalue` est alors faux, et le panneau l'écrit.
- **Un choix impossible reçoit un 422**, avant d'attendre le tour, sans appel à un modèle et sans ligne au registre :
  moteur inconnu ; `copilote-api` hors du mode `api` ; nom de modèle hors de `[A-Za-z0-9._:/-]{1,100}` ; modèle
  absent d'Ollama ; modèle qui ne sait pas converser (un modèle d'embeddings) ; modèle sans appel de fonctions, pour
  `fonctions-*` et `hybride`. `/api/tags` et `/api/show` d'Ollama le disent, en 5 s au plus chacun ; une capacité
  qu'Ollama ne donne pas n'est pas exigée.
- **Un modèle local reste local** (SEC-06). Ollama sert aussi des modèles de son nuage, sous un nom en `:cloud` ou
  `-cloud`, et les liste avec leur serveur (`remote_host`). Le service refuse ces noms, avec `copilote-api` aussi, et ne
  liste pas ces modèles. Pour fermer le nuage sur le serveur même : `OLLAMA_NO_CLOUD=1` dans l'environnement d'Ollama.
- **Ollama injoignable** : rien n'est refusé, la question échoue comme avant (503 et sa ligne au registre).
- **Un moteur est construit au premier usage** d'un couple (moteur, modèle local), puis gardé, huit au plus. Le tour
  reste unique pour tous : le GPU sert un modèle à la fois, et un changement de modèle le recharge.
- La requête d'une question pré-remplie, d'une requête relue ou d'une fiche ne passe par aucun moteur : le choix n'y
  change rien. Il dit seulement quel modèle rédige la réponse des deux premières.

### Routes

`/docs` (Swagger) et `/openapi.json` décrivent les routes, sans jeton (DOC-02). Les noms de champs sont en anglais,
leurs descriptions en français.

- **`GET /health`**, sans jeton : statut (`ok`, ou `degrade` si la base ne répond pas), moteur par défaut, modèle, mode,
  base, version du code (`code_commit`, et `version` du paquet), `database_reachable`, la base joignable sous
  `mizan_copilot` (une requête `select 1` par le bac à sable), et `registry_reachable`, le registre joignable ;
  `degrade` si l'un ne répond pas. Aucune donnée de l'ERP.
- **`GET /v1/views`** : les six vues de `mizan_analytics` et leurs colonnes, chacune avec sa description, lues
  dans les migrations, sans base.
- **`GET /v1/context-questions?product_id=&supplier_id=`** : les questions pré-remplies (`preset_id`,
  `question`), cinq avec les deux identifiants ; sans fournisseur, la fiabilité n'est pas proposée ; sans
  article, les quatre autres non plus. Un identifiant qui n'est pas un entier positif : 422.
- **`GET /v1/moteurs?moteur=&modele_local=`** : pour les Réglages d'Odoo, sans appel à un modèle. `moteurs`, les cinq
  (`nom`, `libelle`, `api`, `disponible` et la `raison` d'une indisponibilité) ; `mode` du serveur,
  `moteur_par_defaut`, `modele_de_reference` ; `modeles_installes` dans Ollama (`nom`, et `outils` : vrai, faux ou
  `null` si Ollama ne le dit pas). Ollama injoignable : liste vide et `raison`, statut 200. Avec les deux paramètres
  facultatifs, `refus` dit ce que `/v1/ask` répondrait à ce choix ; `null` s'il serait accepté.
- **`POST /v1/ask`** : `question` (1 à 1 000 caractères) **ou** `preset_id`, `user_login`, `company_ids` (liste
  non vide d'entiers positifs de PostgreSQL, stricts : `"1"`, `1.5`, `true` ou 2 147 483 648 sont refusés),
  `context` facultatif (`proposal_id`, `product_id`, `supplier_id`, et `question_precedente`, le texte de la dernière
  question comprise, de 1 à 1 000 caractères, refusé avec `preset_id`), `moteur` et `modele_local` facultatifs
  (« Choisir le moteur et le modèle local » ; absents, `MIZAN_COPILOT_ENGINE` et le modèle de référence). Réponse : `answer_id`, `sql` (la requête
  exécutée, régénérée par sqlglot), `columns`, `rows`, `truncated`, `chart`, `confidence`, `essais` (le nombre
  d'essais du modèle derrière la confiance, lu sur le copilote qui a répondu : la confiance est la part de ces essais
  qui donnent la réponse majoritaire ; `null` pour une question pré-remplie, une requête relue et une fiche ; plan
  ERG-01), `abstained`, `message`, `latency_s` (attente du tour et réécriture comprises), `engine`, `model`, `modele_evalue` (vrai pour le modèle de référence et pour
  celui de l'API, faux pour tout autre modèle local, `null` sans modèle), `question_comprise` (la question
  à laquelle le moteur a répondu ; `null` pour une question pré-remplie), `avertissement` (la question précédente
  n'a pas pu être reprise, et pourquoi ; sinon `null`) et `fiche_demandee` (une demande de fiche, à envoyer à
  `/v1/records` ; sinon `null`). `answer_id` est l'identifiant de la ligne du registre, sauf avec `fiche_demandee` :
  la ligne, et la réponse à signaler, sont alors celles de `/v1/records`. Un champ
  inconnu est refusé (422) : mettre le service à jour avant l'add-on.
  `reponse` est la réponse en langage naturel (`service/narration.py`), écrite par le modèle du moteur à partir de la
  requête et des 30 premières lignes ; `null` pour une abstention ou une rédaction en échec : les lignes sont rendues
  quand même. Avec `copilote-api`, ces lignes partent chez Groq. Groq compte les limites par modèle : `qwen/qwen3.8-27b`
  rédige, puis `openai/gpt-oss-20b` en échec (`narration.API_WRITERS`), et `openai/gpt-oss-120b`, dont les requêtes
  restent au SQL, en dernier. `/v1/explain` commence par `openai/gpt-oss-120b`.
- **`POST /v1/explain`** : `question`, `sujet`, `faits` (16 000 caractères au plus, lus par l'add-on avec les droits de
  l'utilisateur), `user_login`, `company_ids`, `moteur` et `modele_local` facultatifs. Le modèle explique un modèle de
  prévision ou un agent d'après ces seuls faits, qui ne sont pas gardés au registre.
- **`POST /v1/records`** (CP-08) : la fiche que `fiche_demandee` a nommée, lue dans Odoo avec la clé de l'acheteur.
  Voir « Consulter une fiche ».
- **`POST /v1/feedback`** (lot 3, HITL-02) : `answer_id`, `user_login`, `verdict` (`erronee` ou `correcte`),
  `corrected_sql` facultative (10 000 caractères au plus, avec `erronee` seulement), `comment` facultatif
  (2 000 caractères au plus). Réponse 201 : `correction_id` et `review_status` (`a_relire`). La requête corrigée
  passe l'analyse du bac à sable (`sandbox.analyse`), sans être exécutée : si elle enfreint une règle, 422 avec
  la règle, et rien n'est écrit. Réponse inconnue du registre : 404. Registre injoignable : 503.

Comportement de `/v1/ask` :

- **Une question à la fois** (décision 6). Une question attend son tour au plus `MIZAN_COPILOT_QUEUE_TIMEOUT`
  secondes, puis reçoit un 503 avec `Retry-After: 30`. Deux questions ne mêlent jamais leurs traces. Limite
  connue : la route est synchrone, et une question qui attend tient un fil d'uvicorn (40 au plus) ; une question
  dont le client a abandonné est quand même répondue, et la suivante l'attend.
- **Les lignes viennent du tirage majoritaire**, déjà exécuté sous les sociétés de l'utilisateur : rien n'est
  réexécuté. Les valeurs sont converties pour JSON : `Decimal` en nombre, dates et horodatages en ISO 8601, le
  reste en texte (un nombre non fini aussi). 1 000 lignes au plus, `truncated` au-delà.
- **Abstention** (CP-04) : ni requête ni lignes ni graphique, et le message explicite de CP-04, qui donne la
  confiance et le seuil.
- **Questions pré-remplies** (décision 8, CP-06) : cinq requêtes figées, paramétrées par les identifiants du
  contexte (entiers validés), exécutées par le bac à sable sous les sociétés de l'utilisateur, sans modèle et sans
  attendre le tour (moins d'une seconde) ; confiance 1,0, moteur `catalogue`, modèle `null` :
  1. `ventes-8-semaines` : ventes livrées de l'article, semaine par semaine, du lundi de la septième semaine
     avant celle du jour jusqu'au jour (`v_ventes_jour`) ;
  2. `fiabilite-fournisseur` : sur les 12 derniers mois de commande, mois en cours compris, taux de livraison à
     l'heure (quantité à temps sur quantité commandée) et retard moyen pondéré par les lignes reçues
     (`v_fournisseurs_perf`) ;
  3. `commandes-en-cours` : achats à recevoir et ventes à livrer de l'article (`v_commandes_en_cours`) ;
  4. `couverture-stock` : stock en main sur les ventes livrées moyennes par jour des 30 derniers jours, jour
     compris ; vide sans ventes (`v_stock_niveau`, `v_ventes_jour`) ;
  5. `historique_decisions` : les dix dernières propositions de l'article, avec leur date, leur quantité, leur
     confiance, leur état, la quantité finale et le motif (`v_propositions`). Sur une base où la migration `0007`
     n'est pas passée, cette question échoue.
- **Requêtes relues** (HITL-04) : une question dont un relecteur a validé la requête reçoit cette requête, sous les
  sociétés de l'utilisateur, sans modèle et sans attendre le tour ; confiance 1,0, moteur `requete-relue`, modèle
  `null`. Voir « Relire un signalement ».
- **Demandes de fiche** (CP-08) : « commande P00012 » passe avant tout le reste. La réponse est une abstention qui porte
  `fiche_demandee`, sans modèle, sans attente et sans ligne au registre : la vraie réponse est celle de `/v1/records`.
- **Lexique de B** (décision 5) : lu sous les sociétés de la question, gardé en mémoire par ensemble de sociétés,
  relu après 10 minutes. Un article d'une autre société n'est donc jamais résolu. Si une requête du lexique
  dépasse les 1 000 lignes du bac à sable, le moteur répond « indisponible » (503) au lieu d'un lexique
  incomplet.
- **Graphique** (décision 9, CP-03) : une règle fixe, sans modèle. Une courbe (`line`) si la première colonne est
  une date ou une période (horodatage, `AAAA-MM`, `AAAA-MM-JJ`) et qu'au moins une autre colonne est numérique,
  sur au moins 2 lignes ; des barres (`bar`) pour une colonne de texte (la première étiquette les barres) et au
  moins une colonne numérique, de 2 à 50 lignes ; sinon aucun graphique.
- **Erreurs** (décision 11) : une panne du modèle (`LlmUnavailable`) ou un lexique trop grand donnent un 503 ; un
  quota épuisé (`RateLimited`), un 503 avec le délai restant dans `Retry-After` ; toute autre exception, un 500
  générique. Aucun message d'exception, aucun nom de fournisseur ni de clé n'atteint une réponse ; le journal ne
  garde que la classe de l'exception. Un jeton absent ou faux : 401, avec `WWW-Authenticate: Bearer`.

### Consulter une fiche (plan CP-08 : CP-08, SEC-05)

« commande P00012 » ou « fiche de l'article E-COM11 » affiche la fiche d'Odoo, lue par l'API JSON-2 **avec les droits de
l'acheteur**. C'est Odoo qui décide de ce qu'il montre, pas le copilote.

1. `/v1/ask` reconnaît la demande par une règle fixe et répond `fiche_demandee` : `{type, reference}`.
2. Odoo fabrique une clé au nom de l'acheteur, pour cette seule fiche, et appelle `POST /v1/records`.
3. Le service lit les libellés (`fields_get`) puis la fiche et ses lignes (`search_read`), et rend le tout.
4. Odoo supprime la clé.

| Fiche (`type`) | Ce qu'on écrit, par exemple | Modèles lus |
|---|---|---|
| `commande_achat` | « P00012 », « Montre-moi la commande d'achat P00012 » | `purchase.order`, `purchase.order.line` |
| `commande_client` | « S00045 », « commande client S00045 » | `sale.order`, `sale.order.line` |
| `transfert` | « réception WH/IN/00012 », « My Co/IN/00038 » | `stock.picking`, `stock.move` |
| `article` | « article E-COM11 », « fiche de l'article FURN_0001 » | `product.product`, `product.supplierinfo` |
| `fournisseur` | « fiche du fournisseur Wood Corner » | `res.partner` |

- **Toute la phrase doit être une demande de fiche.** « Quel est le montant de la commande P00012 ? » va au moteur, comme
  avant. Majuscules, accents, espaces et ponctuation finale ne comptent pas dans la phrase. La référence, elle, est
  cherchée telle quelle, aux majuscules près : le nom d'un fournisseur demande ses accents.
- **Limites.** Une référence suit les séquences d'origine d'Odoo (`P` ou `S` et cinq chiffres ; `WH/IN/` et cinq
  chiffres). Un article demande une référence avec une lettre et un chiffre. Un nom de fournisseur qui commence par
  « de », « du » ou « des », ou qui contient une virgule, n'est pas reconnu : le moteur répond. Une fiche archivée n'est
  pas trouvée, comme dans une recherche d'Odoo. Au plus 5 fiches par demande et 50 lignes par fiche ; la réponse le dit.
- **Un fournisseur est cherché par son nom parmi tous les contacts**, ceux déjà facturés en premier. Odoo n'augmente son
  « rang fournisseur » qu'à la facture : l'exiger cacherait un fournisseur commandé et jamais facturé.
- **Requête** : `type`, `reference`, `question`, `user_login`, `company_ids` (la société courante en premier), `lang`
  (`fr_FR`), `proposal_id` facultatif, et la clé dans l'en-tête `X-Mizan-Odoo-Key`. Clé absente ou mal formée : 422,
  sans aucun appel à Odoo.
- **Réponse** : `answer_id`, `fiches` (`modele`, `id`, `titre`, `champs`, `lignes`, `lignes_tronquees`), `message`,
  `appel` (l'appel JSON-2 qui a cherché la fiche, sans la clé), `latency_s` et `engine` (`json-2`). Un champ vide, ou que
  l'acheteur n'a pas le droit de voir, n'y est pas.

| Odoo répond | Le service rend |
|---|---|
| aucune ligne | 200, « Aucune fiche « P00012 » que vous puissiez lire dans vos sociétés actives. » |
| 403 | 200, « Vos droits dans Odoo ne permettent pas de lire les commandes clients. » |
| 404 en JSON (module absent) | 200, « Ce type de fiche n'existe pas dans cette base d'Odoo. » |
| 401, 404 en HTML, 5xx, redirection, délai (10 s par appel, 45 s en tout), adresse fausse | 502 et un message court ; le registre garde la classe de l'erreur |

Une fiche absente et une fiche d'une autre société donnent le même message.

**La clé** ne sait que lire ces neuf modèles, par `search_read` et `fields_get` : c'est Odoo qui l'impose
(`addons/README.md`, « Consulter une fiche »). Elle expire en deux minutes. Le service ne la garde pas, ne la journalise
pas, ne suit aucune redirection et ne passe par aucun proxy avec elle. Si Odoo et le copilote ne sont pas sur la même base
(`MIZAN_COPILOT_DB`), Odoo la refuse et la réponse est un 502.

### Exemple d'appel

En PowerShell, avec le jeton dans la variable `MIZAN_COPILOT_TOKEN` de la session : il est dans `.env`, que
PowerShell ne lit pas ; ne jamais le taper dans une commande que l'historique garde. Sans session ainsi préparée,
`copilot_service/scripts/essai_service.py` lit le jeton par `config.py` :

```powershell
$entete = @{ Authorization = "Bearer $env:MIZAN_COPILOT_TOKEN" }
$corps = @{ preset_id = "couverture-stock"; user_login = "acheteur"; company_ids = @(1); context = @{ product_id = 39 } } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8010/v1/ask -Headers $entete -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($corps))
```

Réponse (valeurs d'exemple) :

```json
{
  "answer_id": "6f1c2a9e-…",
  "sql": "WITH \"stock\" AS (SELECT COALESCE(SUM(\"stock_en_main\"), 0) AS \"stock_en_main\" FROM \"mizan_analytics\".\"v_stock_niveau\" …",
  "columns": ["stock_en_main", "ventes_par_jour", "couverture_jours"],
  "rows": [[120.0, 4.5, 26.7]],
  "truncated": false,
  "chart": null,
  "confidence": 1.0,
  "essais": null,
  "abstained": false,
  "message": null,
  "latency_s": 0.06,
  "engine": "catalogue",
  "model": null
}
```

Une question en langage naturel se pose de même, avec `question` au lieu de `preset_id` et de `context`.

## Registre (plan HITL-02-CP-06, lot 3 : HITL-02, HITL-03)

Le registre est une base PostgreSQL 16 à part, `copilot_registry`, dans le conteneur `copilot-registry`
(`docker-compose.yml`), possédée par le rôle `mizan_registre`. Le service est le seul à y écrire, sauf la relecture d'un signalement.

- **Migrations.** Les fichiers de `registry/` (`0001_registre.sql`…), à part de ceux des vues (que hache
  `attendus.json`), sont appliqués par le service à son démarrage : un fichier par transaction, noté dans
  `schema_version` ; un fichier appliqué ne l'est plus jamais, un fichier en échec ne laisse rien. Un fichier
  qui gère sa transaction ou contient une commande `psql` est refusé avant tout envoi.
- **`query_log`**, une ligne par question de `/v1/ask` passée par la validation : réponse, abstention, question
  pré-remplie (`engine` = `catalogue`) ou erreur. Champs : `id` (l'`answer_id`), `created_at`, `user_login`,
  `company_ids`, `question` (ou le texte de la question pré-remplie), `preset_id`, `proposal_id`, `engine`,
  `model`, `views` (les vues que nomme la requête exécutée, ou la requête majoritaire sur une abstention),
  `sql` (la requête exécutée, vide sur une abstention), `majority_sql` (gardée même sous le seuil), `confidence`,
  `abstained`, `row_count` (les lignes rendues : 1 000 au plus, un résultat tronqué compte 1 000),
  `latency_s`, `code_commit`, `error` (la classe de l'erreur, jamais son message ; les
  champs de la réponse sont alors vides), `previous_question` (la question précédente envoyée) et
  `understood_question` (celle à laquelle le moteur a répondu, sur laquelle porte un signalement ; vide pour une
  question pré-remplie ou sans tour). **Aucune ligne de résultat** n'est gardée, seulement leur nombre.
  Une fiche de `/v1/records` a aussi sa ligne : `engine` = `json-2`, confiance 1, `row_count` (le nombre de fiches) et,
  depuis la migration `0004`, `odoo_call` (l'appel JSON-2) à la place de `sql`. Ni son contenu, ni la clé.
- **`correction`**, une ligne par signalement : `id`, `query_id`, `created_at`, `user_login`, `verdict`,
  `corrected_sql` (telle que l'utilisateur l'a écrite), `comment`, `review_status` (`a_relire`, puis `acceptee`
  ou `rejetee` à la relecture de HITL-04), `reviewed_at`, et depuis la migration `0003` : `reviewed_by` (le relecteur)
  et `review_note` (le motif d'un rejet).
- **Pas de réponse sans trace.** Si la ligne ne peut être écrite (registre injoignable en 5 s, écriture
  refusée), le service répond 503 et ne rend pas la réponse. Il ne démarre pas sur un registre injoignable.
- **Connexion.** `MIZAN_REGISTRY_HOST`, `MIZAN_REGISTRY_PORT`, `MIZAN_REGISTRY_DB` et `MIZAN_REGISTRY_PASSWORD`,
  lus par `config.py` : `127.0.0.1:5434` depuis le poste, `copilot-registry:5432` dans le compose. Le rôle
  `mizan_registre` est le super-utilisateur de ce seul conteneur (image `postgres`) ; le service n'y exécute que
  ses propres requêtes paramétrées, jamais une requête corrigée.
- **Mot de passe.** L'image `postgres` ne le fixe qu'à la création du volume : changer `MIZAN_REGISTRY_PASSWORD`
  dans `.env` ensuite ne change pas celui du rôle, et le service ne démarre plus (`registre injoignable`). Pour
  le changer sans perdre le registre, le registre démarré : `docker exec -it mizan-copilot-registry psql -U
  mizan_registre -d copilot_registry`, puis `\password mizan_registre` (saisi sans écho, jamais dans
  l'historique), et la même valeur dans `.env`. Supprimer le volume (`down -v`) perd le registre.

**Export (HITL-03).** Le registre démarré, depuis `Mizan/` :

```powershell
uv run python copilot_service/scripts/export_registre.py --sortie outputs/registre
```

Il écrit `query_log.csv` et `correction.csv` : UTF-8 sans BOM, fins de ligne LF, un en-tête, un enregistrement
par ligne de la table, par date de création. Un texte qui contient une fin de ligne, une virgule ou un guillemet
est entre guillemets (RFC 4180) : son enregistrement tient alors sur plusieurs lignes du fichier. Les listes sont
en JSON, les dates en ISO 8601, les booléens `true` ou `false`, une valeur absente un champ vide. La commande
n'affiche que les comptes ; le registre est lu avant toute écriture, et un registre injoignable ne laisse aucun
fichier. Les textes sont gardés tels qu'écrits, un `=` en tête compris : lire les fichiers avec `csv` ou pandas,
ou les importer en texte dans un tableur, jamais les ouvrir directement (une question écrite comme une formule y
serait calculée).

## Relire un signalement (plan HITL-04, lot 1 : HITL-04, CP-05)

Un signalement du panneau (`POST /v1/feedback`) attend au registre, au statut `a_relire`. Un relecteur qui lit le SQL
l'accepte ou le rejette, sur le poste, avec `scripts/relire_signalements.py`. Une requête acceptée rejoint
`eval/text2sql/corrections.jsonl`, que le service lit à son démarrage.

Le registre et la base d'Odoo démarrés, depuis `Mizan/`, sur la copie de l'historique : `mizan20`, presque vide en
2025, rend des lignes qui ne montrent pas les erreurs.

```powershell
$env:MIZAN_COPILOT_DB = "mizan20_hist"
uv run python copilot_service/scripts/relire_signalements.py lister
uv run python copilot_service/scripts/relire_signalements.py accepter 3 --usage exemple
uv run python copilot_service/scripts/relire_signalements.py accepter 4 --usage evaluation --sql juste.sql
uv run python copilot_service/scripts/relire_signalements.py rejeter 5 --motif "La réponse était juste."
```

1. **`lister`** montre chaque signalement à relire : la question comprise, les sociétés de la réponse, la requête
   servie, la requête corrigée, le commentaire, et les dix premières lignes des deux requêtes. Pour une question de
   suite, il donne aussi la question précédente. Pour une fiche d'Odoo (CP-08), il montre l'appel JSON-2. Il n'écrit
   rien et ne montre aucun nom d'utilisateur.
2. **`accepter N --usage exemple`** retient la requête de `--sql`, sinon la requête corrigée, sinon (verdict
   `correcte`) celle qui a été servie. Avec `--usage evaluation`, la question ne sert qu'à évaluer le copilote : elle
   n'est jamais servie ni donnée en exemple.
3. **`rejeter N --motif "…"`** écarte le signalement ; le motif reste au registre.
4. **Servir la correction** : reconstruire l'image et redémarrer le service (`up -d --build`, « Conteneurs »), puis
   proposer `corrections.jsonl` dans une petite PR.

`--relecteur` donne le nom du relecteur, par défaut celui de la session ; il ne va qu'au registre. Les requêtes
s'exécutent en lecture seule, sous le rôle `mizan_copilot`, sur la base de `MIZAN_COPILOT_DB` (`mizan20` par défaut).
La première acceptation ou le premier rejet applique les migrations du registre si le service ne l'a pas fait.

**Refus.** L'outil dit pourquoi et n'écrit rien, ni au registre ni dans le fichier, si :

- le signalement est inconnu, ou déjà relu ;
- le motif d'un rejet est vide, ou fait d'espaces ;
- il porte sur une fiche d'Odoo : aucune requête SQL ne la remplace, il se rejette une fois lu ;
- aucune requête juste n'est donnée ;
- le bac à sable refuse la requête, ou elle échoue à l'exécution ;
- la question est dans le jeu de test (il dit seulement « présente »), ou déjà dans les corrections ;
- elle est dans le jeu de développement, avec l'usage `evaluation` : elle est déjà un exemple de C ;
- elle parle d'une période relative (« le mois dernier ») et la requête n'utilise pas `current_date` ; « aujourd'hui »
  est admis sans elle pour un stock ou des commandes en cours, si la requête n'écrit aucune date ;
- c'est une question pré-remplie : son texte (« cet article ») dépend de la fiche ouverte ;
- c'est une question de suite restée incomplète (« Et en novembre ? ») : son sujet est dans la question précédente ;
- la réponse porte sur une autre société que 1, 2 ou 3 : le format du jeu n'admet que celles-là.

**Avertissements.** `lister` et `accepter` les affichent sans refuser. Dans chaque cas, donner plutôt par `--sql` une
requête juste pour tous :

- la question nomme une société ou sa ville, et la requête ne filtre pas `societe_id` : un utilisateur de plusieurs
  sociétés les verrait additionnées ;
- la requête filtre une société que la question ne nomme pas : un utilisateur d'une autre société ne verrait rien ;
- la question a peut-être une période relative (« dans les 7 jours », « le mois précédent », un mois sans son année),
  et la requête n'utilise pas `current_date` : elle serait fausse plus tard ;
- la question a été posée après une autre et gardée telle quelle : vérifier qu'elle se comprend seule ;
- la requête groupe par le nom de l'article (`article`) sans `article_id` ni `reference` : deux articles du même nom
  (E-COM12 et E-COM13) seraient additionnés.

Une correction déjà acceptée se reprend à la main dans `corrections.jsonl`, avant de reconstruire l'image.

**`corrections.jsonl`** a les clés de `dev.jsonl`, plus `usage` (`exemple` ou `evaluation`, jamais les deux), `origine`
(`registre`, ou `iteration` pour la démonstration de `eval/README.md`), `signalement` (son numéro au registre) et
`relu_le`. L'outil déduit de la requête le niveau, les vues et l'ordre. Un test relit tout le fichier avec les mêmes
règles.

**Ce que le service en fait.**

- Une question d'usage `exemple` posée de nouveau reçoit sa requête relue. Elle doit être la même, à la casse, aux
  accents, aux espaces, aux pluriels simples et à la ponctuation finale près ; une question de suite est comparée une
  fois réécrite. Un autre mois ou un autre article passe par le moteur habituel.
- Si la requête relue échoue, le moteur habituel répond, et le journal du service nomme la correction.
- Le panneau écrit « Requête relue » à la place de la confiance ; le registre, `requete-relue` comme moteur.
- Les mêmes corrections rejoignent les exemples de C et de D (`copilote-local`, `copilote-api`, `hybride`) dans le
  service seulement. `systems.dev_examples()` ne change pas : les systèmes mesurés par QR2 restent les mêmes. Le
  moteur par défaut ne lit aucun exemple ; il ne gagne que les requêtes relues.

## Conteneurs (plan HITL-02-CP-06, lot 3 : REP-02, SEC-05)

`docker-compose.yml` lance deux conteneurs, projet `mizan-copilote` :

| Service | Image | Port publié | Rôle |
|---|---|---|---|
| `copilot-service` | `mizan/copilot-service:0.1.0` (`Dockerfile`) | `127.0.0.1:8010` | L'API, un seul processus uvicorn, utilisateur `copilote` (non root) |
| `copilot-registry` | `postgres:16.15` | `127.0.0.1:5434` | Le registre, volume nommé `copilot-registry`, contrôle `pg_isready` |

Depuis `Mizan/`, la base d'Odoo (`../odoo`) et Ollama (`docker-compose.ollama.yml`) démarrés :

```powershell
$env:MIZAN_CODE_COMMIT = git describe --always --dirty --abbrev=7
docker compose --env-file .env -f copilot_service/docker-compose.yml up -d --build
docker compose --env-file .env -f copilot_service/docker-compose.yml down
```

- **`--env-file .env`** est obligatoire : le conteneur du registre reçoit son mot de passe par l'interpolation du
  compose, et lui seul. Le service lit les secrets dans `../.env` (`env_file`, format `raw` : tel que `config.py`
  le lit). Aucun secret dans l'image, le Dockerfile ni le compose. Ne jamais lancer `docker compose config` ni
  `docker inspect` sur ces conteneurs : ils affichent les valeurs.
- **`down` sans `-v`** : le volume du registre (et celui du journal SEC-06) reste.
- **Base servie** : `$env:MIZAN_COPILOT_DB = "mizan20_hist"` avant `up` pour un essai sur la copie ; `mizan20`
  par défaut. Dans le conteneur, la variable de la session l'emporte sur `.env`.
- **Base d'Odoo, Odoo et Ollama**, publiés sur `127.0.0.1` du poste, sont joints par `host.docker.internal`
  (`extra_hosts: host-gateway` pour Linux) : `MIZAN_COPILOT_DB_HOST` remplace l'hôte de `MIZAN_COPILOT_DSN`,
  sans recopier la connexion. Limite : sous Linux, `host-gateway` n'atteint pas un port publié sur `127.0.0.1`
  seulement ; `compose.yaml`, à la racine (README racine, « Déploiement »), met toute la suite sur un même
  réseau : le copilote y joint `db:5432`, `http://odoo:8069` et `http://ollama:11434`.
- **Image.** `python:3.12.12-slim-trixie` et `uv` 0.9.17, épinglés. `uv sync --locked --no-dev --package
  mizan-text2sql` : ni torch ni le reste de l'espace de travail. D'`eval/text2sql`, seuls
  `dev.jsonl` (les exemples de C) et `corrections.jsonl` (les requêtes relues) y entrent, jamais `test.jsonl`, que
  `.dockerignore` exclut avec `.env`, `data/`, `outputs/`, `mlruns/` et `docs/`. `systems.ROOT` y vaut `/app`. La
  version du code (`MIZAN_CODE_COMMIT`, argument `CODE_COMMIT`) est l'étiquette
  `org.opencontainers.image.revision`, et le `code_commit` du registre.
- **uvicorn** écoute sur `0.0.0.0` dans le conteneur seulement ; le port n'est publié que sur `127.0.0.1`.
- **Journal SEC-06** : `/app/outputs/copilote/sec06-journal.jsonl`, sur le volume `copilot-journal`.
- **Latence** : derrière le port publié de Docker Desktop, une question au modèle a pris 1,7 à 2,3 s de plus
  côté client que son `latency_s` (essai du lot 3) ; sur le poste, l'écart est de 0,02 s.

## Tests

- `tests/test_migrations.py`, sans base, dans la CI : ordre des fichiers, transaction unique de `migrate`, refus
  du contrôle de transaction et des commandes `psql`, `--base` (défaut `mizan20`, toute autre base que
  `mizan20_hist` refusée avant tout envoi) ; vérificateur SCRAM du mot de passe (échange de la RFC 7677).
- `tests/test_sandbox.py` : sans base, dans la CI, une table de requêtes acceptées et refusées avec leur motif,
  le SQL régénéré et qualifié, les sociétés, `MIZAN_COPILOT_DSN`. Sur `mizan20`, sous le rôle (classe
  `TestOnMizan20`, `MIZAN_ODOO_TESTS=1` et `MIZAN_COPILOT_DSN`) : les requêtes acceptées s'exécutent ;
  1 000 lignes et troncature ; bornes de la transaction ; `pg_sleep(6)` arrêté à 5 s ; sociétés ; lecture des
  chaînes ; colonnes de la liste blanche égales au catalogue.
- `tests/test_analytics_odoo.py`, sur `mizan20` (`MIZAN_ODOO_TESTS=1 uv run pytest copilot_service`) :
  rejouabilité, commentaires, droits du rôle, filtre par société, concordance avec Odoo (`odoo shell` en lecture
  seule, dont `display_qty_widget` et `receipt_status` pour les commandes en cours), ventes face à un calcul
  indépendant, livraison et retour partiels, ligne qui sort de la vue quand ses mouvements en attente sont
  annulés. Chaque essai passe par `psql` dans
  une transaction annulée : aucun test ne valide rien sur `mizan20`.
- `tests/test_propositions_odoo.py`, sur `mizan20_demo` et `mizan20_hist` (`MIZAN_ODOO_TESTS=1`), en transaction
  annulée : sur la première, `v_propositions` égale à la table de l'add-on, par société et par état, droits des deux
  rôles, réponses du moteur et de `historique_decisions` ; sur la seconde, vue vide aux mêmes colonnes ; passage
  d'une vue à l'autre quand l'add-on arrive ou part, et migrations rejouées.
- `tests/test_analytics_history.py`, sur `mizan20_hist`, une fois les migrations validées sur la copie
  (`MIZAN_ODOO_TESTS=1`, ignoré sans la base) : par société, article et mois, `v_ventes_jour` et
  `v_achats_lignes` égales à `docs/resultats/sim06-historique.csv`, retard de chaque réception égal au retard
  tiré, commandes en cours ; seules les lignes qu'Odoo tient pour ouvertes sont en cours (aucune vente `SIM06/`,
  les 3 achats `SIM06/` non reçus, 36 lignes de vente et 7 d'achat de la démonstration) ; rien en société 2 ;
  droits rétablis sur la copie. Lecture seule, en `odoo`.
- `tests/test_evaluation.py`, sans base, dans la CI : format du jeu et ses refus, lecture des fichiers (BOM, UTF-8,
  U+2028, JSON illisible), dates relatives, vues lues, `order by`, imbrication, partage sur des `id` fabriqués,
  auteurs et part des tiers ; normalisation et horodatages, comparaison stricte et souple (ordre, permutation,
  doublons, troncature, colonnes de mêmes valeurs sans lenteur), script et comparaison des empreintes, intervalles
  de Wilson publiés (Newcombe, 1998) et formes closes ; contrôles statiques du lot 3 : `sql_brut` (périmètre,
  instruction, fonctions, casse des noms, tailles, SQL régénéré), déterminisme (`distinct on`, fenêtres, cadres,
  `tablesample`), décision 9, clé ou société répétée, `ordre` d'une question sans réponse, NaN ; lot 4 : clé
  `categorie`, lecture des sources et des lignes écartées et leurs refus, traçabilité, note sur l'unicité des clés
  d'une fenêtre ordonnée ou d'un `limit` interne, définition des vues dans l'empreinte ; lot 5 : ligne placée deux
  fois vue par `check_sources` seul, `offset` interne, « Unique » avec une majuscule.
- `tests/test_catalog.py`, `test_baseline_regex.py` et `test_function_calling.py`, sans base ni modèle, dans la CI
  (lot 5 de CP-05) : un faux bac à sable donne le lexique (`tests/conftest.py`). Normalisation, lexique, mentions
  et ancrage ; schéma de chaque outil ; chaque entrée, rendue avec chacune de ses options, passe
  `sandbox.analyse` ; refus de chaque règle avec sa raison. A : périodes, motifs sur des questions fabriquées,
  jamais tirées du jeu, abstentions. B, avec un faux modèle : lecture de l'appel (outils, JSON, bloc, balises),
  tirages nuls et leurs raisons, majorité et abstention sous τ, invite sans valeur du lexique ni ligne de
  résultat, mode local seulement, invite réelle sous `num_ctx`. Lot 1 de QR2 (suite 5 de la revue du lot 5) :
  mention en mot entier, ancrage d'un partenaire, gardes de A (achats, mots hors du domaine, plusieurs
  fournisseurs, date promise, appel refusé), bloc illisible parmi plusieurs.
- Service (lot 2 du plan HITL-02-CP-06), sans base ni modèle, dans la CI :
  - `tests/test_service_settings.py` : défauts, lecture de l'environnement et de `.env`, refus de démarrer
    (jeton, moteur, mode, délai, clé de Groq, connexion mal formée ou d'un autre rôle), aucun secret dans un
    `repr` ni une erreur, jamais le rôle ni la connexion de CP-09 ;
  - `tests/test_service_offer.py` (plan CP-02/ODO-08), sur un faux Ollama qui note ses appels : sans choix, le même
    moteur et pas un appel de plus ; les cinq moteurs et leurs réglages ; chaque refus, sans appel au modèle ;
    `modele_evalue` ; huit moteurs gardés ; `/v1/moteurs` ; les mêmes noms et libellés que l'add-on ;
  - `tests/test_service_engines.py` : B, C-local et D sur un faux modèle, réponse du tirage majoritaire sans
    réexécution, abstention, lexique par sociétés et relu après 10 minutes (horloge factice), lexique trop
    grand, `sends_out` pour `ServiceClient` et pour le client de `copilote-api`, tour de parole ;
  - `tests/test_service_context.py` et `test_service_charts.py` : les cinq requêtes passent l'analyse du bac à
    sable, identifiants refusés, question 2 sans fournisseur ; la règle du graphique, cas par cas ;
  - `tests/test_service_app.py` (`TestClient`) : 401 sur chaque route `/v1/*`, `/health` sans jeton,
    validation, champs d'une réponse, abstention, conversion des valeurs, 503 et 500 sans détail, attente du
    tour, deux questions à la fois, questions pré-remplies sans modèle, `/v1/views`, `/docs` et
    `/openapi.json`, démarrage refusé sans jeton ; questions de suite : question comprise donnée au moteur, rendue et
    inscrite, chaque garde-fou, même tour et même durée, aucun appel sans question précédente ;
  - `tests/test_rewriting.py` : la réponse lue ou refusée, l'invite (deux questions et le jour, ni ligne ni requête),
    jamais une API ; les dates de la décision 17 sont dans `tests/test_catalog.py` ;
  - `eval/tests/test_systemes_service.py` : chaque moteur est le système évalué (modèle, N, température, τ,
    exemples, budget, client), et envoie les mêmes messages, options et outils, correction comprise.
- Registre, signalement, export et conteneurs (lot 3 du plan HITL-02-CP-06). Les tests qui demandent une base
  tournent sur le serveur PostgreSQL de `MIZAN_REGISTRY_TEST_DSN`, où chaque test crée sa propre base vide puis
  la supprime (fixture `registry_dsn` de `tests/conftest.py`), jamais sur la base du registre ; sans la
  variable, ils sont sautés. Dans la CI, le service `postgres:16.15` du job `tests` ; sur le poste, le
  conteneur du registre :

  ```powershell
  docker compose --env-file .env -f copilot_service/docker-compose.yml up -d copilot-registry
  $env:MIZAN_REGISTRY_TEST_DSN = "host=127.0.0.1 port=5434 dbname=postgres user=mizan_registre"
  uv run pytest copilot_service
  ```

  Le mot de passe n'est pas dans la variable : le code le lit (`MIZAN_REGISTRY_PASSWORD`).
  - `tests/test_registry.py` : migrations sur une base vide, puis une seconde fois sans effet, `schema_version`
    à jour, une transaction par fichier, contrôle de transaction refusé ; une ligne de `query_log` avec chaque
    champ, celle d'une erreur ; un signalement `a_relire` ; une réponse inconnue n'écrit rien ; verdicts et
    statuts vérifiés par la base ; registre injoignable sans rien citer de sa connexion ; les vues d'une requête ;
  - `tests/test_service_registry.py` : une ligne par réponse, abstention, question pré-remplie, erreur et
    attente du tour, rien pour une requête mal formée ; aucune ligne de résultat gardée ; registre injoignable :
    503 et aucune réponse ; `/v1/feedback` : 404, 422 sans écriture, signalement `a_relire` avec son
    utilisateur ; migrations au démarrage, démarrage refusé sur un registre injoignable ;
  - `tests/test_relire_signalements.py` (HITL-04) : la liste, l'acceptation et le rejet, et chaque refus, qui laisse le
    registre et le fichier tels quels ; `tests/test_corrections.py`, sans base : le format du fichier, ses règles, les
    périodes relatives, ce qui est servi, et le vrai fichier relu avec les mêmes règles ;
  - `tests/test_records.py` et `tests/test_service_records.py` (CP-08), avec un faux Odoo : les demandes reconnues et
    celles laissées au moteur, aucune question des fichiers de questions détournée ; les appels envoyés, les refus et les
    pannes, la clé absente de tout journal, erreur, registre et réponse, `/v1/ask` inchangé ailleurs ; les modèles
    ouverts par l'add-on sont ceux que lit le service ;
  - `tests/test_export_registre.py` : les deux CSV, leurs en-têtes, UTF-8, LF, un enregistrement par ligne,
    valeurs, comptes seuls à l'écran, aucun secret ;
  - `tests/test_service_containers.py`, sans Docker : Dockerfile (images épinglées, `uv sync`, `dev.jsonl` et `corrections.jsonl`,
    utilisateur non root, un uvicorn), `.dockerignore`, compose (images, ports sur `127.0.0.1`, secrets par
    `.env`, `host.docker.internal`, volumes, `pg_isready`) et CI (job `tests` et son PostgreSQL) ;
  - dans `test_service_app.py`, `test_service_settings.py` et `test_service_engines.py` : validation d'un
    signalement, registre de `/health`, `code_commit` sans git, connexion du registre, hôte de la base, exemples
    du développement exigés, réponse rendue du tirage de `answer_seed` même quand la graine 1 est hors de la
    majorité.
- Service, marqués `odoo` (`MIZAN_ODOO_TESTS=1`), en lecture seule : `tests/test_service_odoo.py` (les cinq
  questions pré-remplies sur un article et un fournisseur de la société 1 de `mizan20_hist`, au 31 octobre
  2026 : des lignes, et rien d'une autre société ; aucune ligne pour `historique_decisions`, la copie n'ayant pas
  l'add-on) ; `test_sandbox_brut.py` nomme, sur les deux bases, les
  fonctions de la liste blanche qui prennent une ligne (`concat`, `count` et huit fenêtres ou agrégats
  d'ensemble ordonné).
- `tests/test_hybrid.py` et `test_choice.py`, sans base ni modèle, dans la CI (lot 1 de QR2) : D sur deux faux
  pipelines (B au-dessus de son seuil sans appeler C, B sous son seuil ou fait de tirages nuls qui passe la
  main à C, abstention sous τ_C^D, confiance et branche, raisons de B, mode local seulement) ; coût de chaque
  couple calculé à la main et ex æquo ; McNemar exact sur des cas calculés à la main et règle du § 4 (le
  meilleur, le plus sûr, le plus rapide, seuils de fuite et de latence). `test_prompts.py` et `test_pipeline.py`
  ajoutent le gabarit « raisonnement » du pipeline, son budget de 1 024 jetons et `PromptTooLong`.
- Lot 2 de QR2, sans base ni modèle, dans la CI :
  - `tests/test_role_brut.py` : la migration 0006 accorde exactement les colonnes de `schema-brut.json` et de
    `sandbox.RAW_COLUMNS`, n'agit que sur `mizan20_hist`, et la connexion du rôle passe par le vérificateur
    SCRAM ;
  - `tests/test_sandbox_brut.py` : refus avant toute connexion (tables hors du périmètre, catalogue, fonctions,
    écritures, ligne entière, notation fonctionnelle `q.n` sur une CTE, une sous-requête, un `VALUES` ou une
    table, corrélée ou non), choix de la base, SQL régénéré ; des deux côtés, la garde G (un nom de F, `record`
    ou un type de ligne refusé quelle que soit sa source, G disjointe des colonnes, aucun nom de F dans la liste
    blanche), un nom à trois parties, une jointure entre parenthèses avec alias et les noms corrélés acceptés ;
    côté brut, une colonne non accordée sur toutes les tables nommées `q`, imbriquée ou non, et les noms
    laissés à PostgreSQL (CTE, sous-requête, `VALUES`, `q` sans source). Sur
    `mizan20_hist`, sous le rôle (classe `TestOnMizan20Hist`, `MIZAN_ODOO_TESTS=1`) : colonnes accordées lues,
    autres refusées, et F recalculée sur le catalogue ;
  - `tests/test_brut.py` : invite de C-brut (schéma, sociétés comme Odoo, opérateurs JSON refusés, aucun
    exemple), boucle de correction, `PromptTooLong` ;
  - `tests/test_prompt_fingerprints.py` : empreintes des invites existantes ;
  - `tests/test_sandbox.py` ajoute la connexion perdue, qui remonte, et le délai, qui reste un refus ;
  - `tests/test_llm.py` ajoute les coupures pendant la réponse, pour chaque client, et le délai.
