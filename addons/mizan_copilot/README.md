# Add-ons Odoo 20

- `mizan_copilot` : panneau conversationnel OWL, restitution tableau / graphique / SQL, signalement des erreurs
  (ODO-05, ODO-07, ODO-08 ; plan `docs/plans/ODO-05-addon-copilote.md`).
- `mizan_smart_buyer` : propositions de commande du `rl-service`, décisions de l'acheteur (valider, modifier,
  rejeter), demandes de prix en brouillon, registre des décisions, tableau de bord (ODO-01 à ODO-09 ; plan
  `docs/plans/ODO-01-addon-smart-buyer.md`). Il dépend de `mizan_copilot` et reprend ses groupes et l'app
  « Mizan ».

Exigences : ODO-01 à ODO-09 (cahier des charges, section 6.4).

## Installer `mizan_copilot`

`../odoo/docker-compose.yml` monte ce dossier (`../Mizan/addons`) sur `/mnt/extra-addons`, l'unique dossier de
`addons_path`. Depuis `Mizan/` :

```powershell
docker compose -f ../odoo/docker-compose.yml up -d
docker compose -f ../odoo/docker-compose.yml run --rm odoo odoo -d mizan20 -i mizan_copilot --stop-after-init
docker compose -f ../odoo/docker-compose.yml restart odoo
```

Après un changement, remplacer `-i` par `-u`. Redémarrer le service `odoo` après chaque `-i` ou `-u` : son serveur
garde sinon l'ancien registre. L'installation n'ajoute que le module (groupes, menus, paramètres), aucune donnée
métier.

**Mettre à jour le service du copilote avant l'add-on.** Le service refuse un champ qu'il ne connaît pas. Un panneau
récent avec un service d'avant les questions de suite répond encore, mais il ne garde aucune question : ce service ne
lui rend pas de question comprise, et le panneau n'en envoie alors pas. Avec un service d'avant les fiches, « commande
P00012 » va au moteur, comme toute autre question. Avec un service d'avant le choix du moteur, en revanche, **toute
question libre est refusée** (422) : l'add-on envoie toujours le moteur et le modèle des Réglages.

## Choisir l'article et le fournisseur

Les deux champs donnent les questions pré-remplies. Le fournisseur se cherche comme dans un bon de commande d'Odoo : tous
les contacts sont trouvables, ceux qui ont déjà une facture fournisseur en premier. Un client apparaît donc aussi. Ne pas
filtrer sur `supplier_rank > 0` : Odoo n'augmente ce rang qu'à la validation d'une facture, et un fournisseur qui a des
commandes sans facture disparaîtrait de la liste.

## Questions de suite (plan CP-01, lot 2)

« Et en novembre ? » se comprend d'après la question d'avant. Le panneau envoie avec chaque question libre la
**dernière question comprise** (`question_precedente`), et le service la complète avant d'y répondre.

- **Ce qui part** : le texte de cette question seulement, jamais une ligne, une requête ni une réponse.
- **Ce qui ne compte pas** : une question pré-remplie n'en envoie pas et n'en devient pas une. Une erreur, ou une
  réponse dont l'avertissement dit que la question précédente n'a pas pu être reprise, laisse la mémoire telle quelle.
- **Ce qui l'efface** : recharger la page, quitter le panneau ou passer à une autre proposition. Rien n'est gardé dans
  le navigateur ni dans Odoo.
- **Ce que voit l'acheteur** : « Question comprise : … » sur la carte, quand elle diffère de la question écrite, et
  l'avertissement s'il y en a un. Un signalement porte sur la question comprise, que la fenêtre rappelle.

## Consulter une fiche (plan CP-08)

L'acheteur écrit « commande P00012 », « réception WH/IN/00012 », « article E-COM11 » ou « fiche du fournisseur Wood
Corner », et le panneau affiche la fiche d'Odoo : ses champs, ses lignes et un bouton « Ouvrir dans Odoo ». **Il ne voit
que ce qu'Odoo lui montrerait à l'écran.** `copilot_service/README.md` (« Consulter une fiche ») donne les phrases
reconnues et les messages.

La fiche est lue par l'API JSON-2, au nom de l'acheteur. Il faut pour cela une clé d'API à lui, qu'il n'a pas à créer :

- **Une clé par fiche.** Quand le service répond « fiche demandée », `mizan.copilot.client` en crée une dans une
  transaction à part, l'envoie au service dans un en-tête, puis la supprime, que la lecture ait réussi ou non. Elle
  expire seule après deux minutes. Elle ne va jamais au navigateur ni dans un journal.
- **Une clé qui ne sait que lire.** Une clé ordinaire (portée `rpc`) peut aussi confirmer une commande. Celle-ci porte la
  portée `mizan.consultation`, qu'Odoo n'accepte nulle part. `models/res_users_apikeys.py` l'accepte sur
  `/json/2/<modèle>/search_read` et `/json/2/<modèle>/fields_get`, pour neuf modèles écrits dans le code. Partout
  ailleurs, Odoo la refuse, comme une clé inconnue.
- **Les autres clés ne changent pas.** La vérification d'Odoo passe toujours en premier ; celle de Mizan n'est essayée que
  si elle a échoué.

Odoo note chaque clé créée et supprimée dans son journal, sans la clé elle-même : deux lignes par fiche, c'est normal.

Après une mise à jour de l'add-on, redémarrer Odoo : la portée est du code, chargé au démarrage.

## Lire une réponse (plan ERG-01)

Le service rend les colonnes et les valeurs de la requête telles qu'elles sont.

- **Phrase.** Pour une question libre, la carte commence par la réponse en une à trois phrases, dans la langue de la
  question, rédigée à partir du résultat (`reponse`). Le tableau, le graphique et la requête restent dessous : ils font
  foi. Si la phrase n'a pas pu être rédigée, la carte le dit et montre le résultat seul. Une question pré-remplie n'a pas
  de phrase.
- **Confiance.** Pour une réponse du modèle, la carte écrit « 5 essais sur 5 donnent cette réponse. À vérifier avant
  de décider. », d'après le champ `essais` du service (le nombre d'accords est l'arrondi de `confidence × essais`) ; une
  bulle dit comment ils sont comptés. Une abstention écrit « 2 essais sur 5 donnent la même réponse. », puis le message
  du service. Question pré-remplie : « Question pré-remplie : requête écrite à l'avance. » ; requête relue : « Requête
  relue par une personne. ». Un service plus ancien, sans `essais`, donne « Accord des essais : 100 % ».
- **En-têtes.** `models/labels.py` écrit chaque nom de colonne en français (`quantite_livree` → « Quantité livrée »,
  `article_id` → « Article (identifiant) », `b0` → « règle d'Odoo ») ; `ask` les ajoute à la réponse (`labels`), et le
  graphique prend les mêmes. Le nom brut reste en bulle sur l'en-tête, pour retrouver la colonne dans la requête. Un
  mot nouveau d'une vue du copilote fait échouer `copilot_service/tests/test_labels.py` tant qu'il n'est pas classé.
- **Dates.** Une valeur `AAAA-MM-JJ`, ou un horodatage à minuit (`date_trunc`), s'écrit comme une date d'Odoo, dans la
  langue de l'utilisateur, sans conversion de fuseau : `2026-10-01` reste le 1er octobre.
- **Moteur et durée.** L'en-tête du panneau dit « Copilote prêt », puis le moteur et le modèle des Réglages, en orange
  si la question quitte l'entreprise. Il est relu quand l'acheteur entre dans le champ de la question, puis après
  chaque réponse : un panneau déjà ouvert suit donc les Réglages. Chaque réponse porte en petit
  « copilote-local · <modèle> · 3 s », la durée arrondie à la seconde (« moins d'une seconde » sous une demi-seconde),
  comme la carte d'une fiche ; « (modèle non évalué) » suit un modèle local que l'étude n'a pas évalué.

## Expliquer un modèle

La liste « Interroger » propose « Les données », puis les modèles de prévision et les agents (PPO, DQN) entraînés dans
`stock_demand_forecast` ; la liste « Produit » choisit l'article, ou le modèle en général. La question porte alors sur ce
modèle : « Comment expliquer les prédictions de ce modèle ? ».

- `models/explainer.py` lit, **avec les droits de l'utilisateur**, ce que l'entraînement a enregistré : l'explication,
  les erreurs mesurées, les prévisions, les coûts et les dernières décisions. Rien n'est recalculé.
- Le service (`POST /v1/explain`) rédige le texte à partir de ces seuls faits. Un agent est un réseau de neurones : ce
  qu'il observe et ce qu'il coûte sont connus, la raison exacte d'une quantité ne l'est pas.
- Le graphique vient d'Odoo, pas du modèle de langage.
- Sans `stock_demand_forecast`, ou sans droit de le lire, la liste n'apparaît pas.

## Paramètres

Paramètres > Mizan, réservés à l'administrateur (`base.group_system`) :

| Champ | Paramètre système | Valeur |
|---|---|---|
| URL | `mizan_copilot.service_url` | Aucune par défaut ; `http` ou `https`. Sous Docker Desktop : `http://host.docker.internal:8010` |
| Jeton | `mizan_copilot.token` | Aucun par défaut ; celui du service (`MIZAN_COPILOT_TOKEN`) |
| Délai | `mizan_copilot.timeout` | 180 s par défaut : l'attente du tour (120 s), puis une réponse du modèle |
| Moteur du copilote | `mizan_copilot.engine` | `fonctions-qwen7b-propositions` par défaut |
| Modèle local | `mizan_copilot.local_model` | `qwen2.5-coder:7b-instruct-q4_K_M` par défaut |

`localhost` ne convient pas : depuis le conteneur d'Odoo, c'est le conteneur lui-même. Le navigateur ne parle
jamais au service. Il appelle quatre routes d'Odoo (`/mizan_copilot/health`, `/context_questions`, `/ask` et
`/feedback`), et le modèle `mizan.copilot.client` envoie lui-même le jeton, le login de l'utilisateur et ses
sociétés actives.

**Avec des workers** (`workers` > 0), `limit_time_real` (120 s par défaut) doit dépasser le délai du copilote, sinon
Odoo tue le worker pendant l'attente. Chaque question en attente occupe un worker. Sans worker, comme dans
`../odoo/`, rien à régler.

## Choisir le moteur du copilote (plan CP-02/ODO-08)

**Pour l'administrateur**, dans Paramètres > Mizan > Copilote. Aucun fichier à modifier, rien à redémarrer : le choix
vaut pour toute la base, dès la question suivante. L'acheteur ne choisit pas ; il voit en haut du panneau ce qui lui
répond.

| Moteur | Quand le choisir |
|---|---|
| Local, recommandé : le modèle choisit une requête écrite à l'avance | Par défaut. Il ne répond qu'aux questions prévues, propositions d'achat comprises |
| Local : la même chose, sans les requêtes sur les propositions | Pour retrouver exactement le moteur évalué |
| Local : le modèle écrit lui-même la requête SQL | Pour des questions plus libres, ou avec un modèle sans appel de fonctions |
| Local : requête écrite à l'avance d'abord, puis requête écrite par le modèle | Pour les deux à la fois, avec des réponses plus longues à venir |
| Modèle externe par API (Groq) | Seulement si l'entreprise accepte que les questions, la description des vues et les exemples partent chez Groq, ainsi que les 30 premières lignes de chaque résultat et les chiffres des modèles expliqués |

- **Modèle local** : la liste donne les modèles installés sur le serveur. « (évalué, recommandé) » marque celui de
  l'étude ; avec un autre, chaque réponse porte « modèle non évalué ». Il sert aussi à comprendre les questions de
  suite, même avec le modèle externe.
- **Un autre modèle que ceux de la liste ?** Demander à l'informaticien de l'installer, en lui donnant son nom exact :
  `docker compose exec ollama ollama pull <nom>` (README de la racine, « Déploiement »). Recharger ensuite la page des
  Réglages : il est dans la liste. Un modèle du nuage d'Ollama (`…:cloud`) n'y est jamais et le service le refuse : il
  enverrait les questions hors de l'entreprise.
- **Le modèle externe est refusé ?** Il faut que l'informaticien l'autorise sur le serveur du copilote :
  `MIZAN_COPILOT_MODE=api` et une clé de Groq dans `.env`, puis relancer le copilote. La clé ne se saisit jamais dans
  Odoo : elle serait lisible par tout administrateur et copiée dans chaque sauvegarde. **Pas avec la suite déployée par
  `compose.yaml`** : elle ne sert pas le modèle externe et ne donne pas la clé au copilote, qui refuserait alors de
  démarrer, moteurs locaux compris.
- **À l'enregistrement**, le service vérifie un moteur ou un modèle qui change. S'il le refuse, la raison s'affiche et
  rien n'est enregistré. S'il est injoignable, le choix est enregistré sans vérification.
- **« Vérifier le copilote »** montre l'état du service, le moteur et le modèle enregistrés, si le service les accepte,
  et les modèles installés.

La liste vient de la route `/v1/moteurs` du service, à chaque ouverture de la page. Le champ est un texte muni de sa propre
liste (`static/src/settings/copilot_model_field.js`) : Odoo garderait les choix d'une sélection avec la vue, sur le
disque du navigateur. Les libellés des moteurs sont dans `models/engines.py` ; un test du service les compare aux siens.

## Groupes

| Groupe | Droits |
|---|---|
| Acheteur Mizan (`mizan_copilot.group_mizan_buyer`) | Voit l'app « Mizan » et emploie le copilote |
| Responsable Mizan (`mizan_copilot.group_mizan_manager`) | Implique « Acheteur Mizan » ; `mizan_smart_buyer` lui donnera plus de droits. Donné à l'administrateur à l'installation |

Sans « Acheteur Mizan », chaque méthode du client lève `AccessError`, quelle que soit la route.

## Tests

Les tests Odoo tournent sur une base jetable, avec un service simulé : aucune requête ne sort. Pour les fiches,
`tests/test_records.py` envoie de vraies requêtes JSON-2 à l'Odoo du test et compare, pour quatre profils, ce que rend la
clé et ce que rend l'ORM à cet utilisateur : mêmes fiches, mêmes champs, mêmes refus.

```powershell
docker compose -f ../odoo/docker-compose.yml run --rm odoo odoo -d mizan_copilot_test -i mizan_copilot --test-enable --test-tags /mizan_copilot
docker compose -f ../odoo/docker-compose.yml exec -T db dropdb -U odoo --if-exists --force mizan_copilot_test
```

Le code de sortie est non nul si un test échoue. Il est nul, sans aucun test, si Odoo ne trouve pas le module :
lire aussi la ligne « 0 failed, 0 error(s) of N tests ». `--force` ferme la connexion que le serveur d'Odoo garde
ouverte sur la base jetable.

À chaque PR, le job `odoo` de `.github/workflows/ci.yml` installe le module sur une base vierge et lance ces tests.
L'image d'Odoo n'a pas de navigateur, mais elle a Node : `tests/test_panel.py` y lance `tests/panel_harness.js`, qui
charge le vrai code du panneau avec de faux imports et vérifie ce qu'il envoie et ce qu'il retient. Le rendu des
gabarits, lui, se vérifie à l'écran. Pour lancer ce banc seul :

```powershell
node addons/mizan_copilot/tests/panel_harness.js addons/mizan_copilot/static/src/copilot_panel
```

## Intégrer le panneau dans un formulaire (`mizan_smart_buyer`)

Le composant `CopilotPanel` (`mizan_copilot/static/src/copilot_panel/copilot_panel.js`) s'ouvre par l'action client
`mizan_copilot.panel`, ou se place dans un autre composant :

```js
import { CopilotPanel } from "@mizan_copilot/copilot_panel/copilot_panel";
```

```xml
<CopilotPanel t-key="this.proposalId" productId="this.productId" supplierId="this.supplierId"
              proposalId="this.proposalId"/>
```

- `productId` : identifiant `product.product` ; `supplierId` : identifiant `res.partner` ; `proposalId` : identifiant
  de la proposition, noté au registre du service. Les trois sont facultatifs.
- Une action les donne dans son contexte, sous les mêmes noms : `{'productId': 12, 'supplierId': 34}`.
- Ils sont lus à l'ouverture : changer `t-key` pour changer de proposition.
- Sans action, le panneau n'affiche pas la barre du haut.

C'est ce que fait le widget de vue `mizan_copilot_panel` de `mizan_smart_buyer`
(`static/src/copilot_panel_widget/`), placé dans le formulaire de proposition : ses trois propriétés viennent de
l'enregistrement.

## `mizan_smart_buyer` : propositions et décisions

L'add-on dépend de `mizan_copilot` et de `purchase_stock`. Il ajoute à l'app « Mizan » les menus « Propositions »,
« Tableau de bord » et « Passages », à côté de « Copilote ».

### Installer et régler

```powershell
docker compose -f ../odoo/docker-compose.yml run --rm odoo odoo -d <base> -i mizan_smart_buyer --stop-after-init
docker compose -f ../odoo/docker-compose.yml restart odoo
```

Paramètres > Mizan, bloc « Propositions », réservé à l'administrateur :

| Champ | Paramètre système | Valeur |
|---|---|---|
| Propositions Mizan | `res.company.mizan_proposals_enabled` | Case de la société courante, décochée par défaut |
| URL | `mizan_smart_buyer.service_url` | Aucune par défaut ; `http` ou `https` et un nom d'hôte ; barre finale retirée |
| Jeton | `mizan_smart_buyer.token` | Aucun par défaut ; celui du `rl-service` |
| Délai | `mizan_smart_buyer.timeout` | 120 s par défaut, pour les propositions d'une société |
| Seuil de confiance faible | `mizan_smart_buyer.low_confidence` | 0,6 par défaut (au moins 3 agents sur 5) ; « Confiance faible » : confiance < seuil |

Le Responsable Mizan coche « Approvisionné par Mizan » dans l'onglet Achats du formulaire d'un article. Aucune URL
ni aucun secret dans le code : le jeton ne quitte le serveur d'Odoo que dans l'en-tête des requêtes au service.

**Le marquage vaut pour la société courante** (plan DEMO, décision 5), comme les réglages d'achat d'Odoo : la case
est cochée dans chaque société qui approvisionne l'article. Elle porte sur le **modèle d'article**, donc sur
toutes ses variantes. Limite : un modèle partagé par deux variantes, dont une seule est suivie dans une société,
y rend l'autre éligible aussi. Le `rl-service` l'écarte alors, avec son motif, et le passage de la société est
« partiel ». C'est le cas dans `mizan20_demo` : le modèle de E-COM12 et E-COM13, marqué dans la société 3 pour
E-COM13, y fait demander E-COM12, que le service écarte (« Article sans modèle Mizan pour cette société »).

**Base où l'add-on était déjà installé.** Aucune migration n'est fournie : aucune base ne l'avait à ce lot (plan
DEMO, décision 5). Le champ `mizan_managed` y passe de booléen à propre à chaque société (colonne `jsonb`), et
PostgreSQL refuse de convertir un booléen en `jsonb` : `-u mizan_smart_buyer` échoue. Sur une telle base,
désinstaller puis réinstaller l'add-on, puis refaire le marquage.

**Avec des workers** (`workers` > 0), `limit_time_real` et `limit_time_real_cron` (120 s par défaut) doivent
dépasser le délai des propositions, plus 15 s pour l'envoi des décisions en attente : sinon Odoo tue le worker
pendant le passage, qui ne laisse alors aucune ligne. Sans worker, comme dans `../odoo/`, rien à régler.

### Groupes et droits

| Groupe | Droits |
|---|---|
| Acheteur Mizan | Lit les propositions et leurs options ; décide par Valider, Modifier ou Rejeter ; « Estimer le coût ». Implique « Achats : utilisateur » : la décision confirme ou annule la demande de prix avec ses droits |
| Responsable Mizan | En plus : « Demander les propositions », « Renvoyer au registre », le tableau de bord, les passages, la case « Approvisionné par Mizan » |

Personne n'écrit une proposition directement : le passage les crée, en `sudo`, et chaque geste écrit sa décision
après avoir vérifié le groupe et la lecture de la proposition. Une ligne sans groupe,
`[('company_id', 'in', company_ids)]`, limite propositions, options et passages aux sociétés actives de
l'utilisateur. « Écran natif » (suggestion d'Odoo) est réservé à « Inventaire : administrateur », le seul groupe
qu'Odoo autorise sur cet écran.

### Le passage et son journal

La tâche planifiée « Mizan : propositions du jour » (quotidienne, à 3 h UTC à partir du lendemain de
l'installation ; fréquence réglable sur la tâche) et le bouton « Demander les propositions » (société courante)
appellent `mizan.proposal._run_proposals()`. Pour chaque société dont la case est cochée :

1. les décisions restées à envoyer au registre sont renvoyées ;
2. `POST /v1/proposals` demande les variantes marquées dans cette société, actives, stockées et achetables, sans
   société ou de cette société, sans proposition « proposée » dans la société (par paquets de 100 au plus) ;
3. chaque élément accepté de quantité positive donne une proposition et sa demande de prix **en brouillon**
   (fournisseur, société, origine = la proposition, une ligne de l'article dans son unité de base, taxes du
   fournisseur) ; une quantité nulle ne donne rien.

Le passage ne confirme jamais une demande de prix (ODO-03). Chaque passage écrit une ligne dans « Passages » :
début, durée, société, déclencheur et utilisateur, statut (`ok`, `partiel` si un élément est refusé ou un article
écarté, `erreur`), message, et les nombres d'articles demandés, de propositions créées, de « rien à commander »,
d'articles écartés par le service, d'éléments refusés et de décisions renvoyées. Un échec du service ne lève rien
et ne crée rien : son message va au journal, et dans la notification du bouton.

La liste des passages porte des titres courts (Demandés, Créées, Rien, Écartés, Refusés, Renvoyés) ; le survol d'un
titre donne la bulle du champ, et le formulaire garde les libellés complets (plan ERG-01, décision 6).

**Lire une proposition** (plan ERG-01). La confiance est la part des 5 agents de l'ensemble (RL-07) qui proposent une
quantité à un lot près de la médiane : le formulaire écrit « 60 % · 3 agents sur 5 ». B1 et B0 s'affichent « Règle
optimisée » et « Règle d'Odoo » ; leurs identifiants (`b1`, `b0`) restent ceux du service, du registre et des API.
Les coûts et leurs bornes s'écrivent dans la devise de la société (`currency_id` lié, non stocké, `widget="monetary"`
sur des champs `Float` : aucune colonne ne change en base). Un libellé d'option changé demande la mise à jour du
module (`-u mizan_smart_buyer`).

Les décisions : *Valider* confirme la demande de prix telle quelle ; *Modifier* écrit la nouvelle quantité sur la
ligne, puis confirme ; *Rejeter* annule. Une confirmation ou une annulation faite directement dans Achats est aussi
la décision de la proposition (`validee`, `modifiee` ou `rejetee`). Chaque décision part ensuite à
`POST /v1/decisions` ; un échec la laisse « à envoyer », avec son message, jusqu'au passage suivant ou à
« Renvoyer au registre ».

### Contrat attendu du `rl-service`

Jeton `Authorization: Bearer <jeton>` sur tout `/v1/*`. Quantités dans l'unité de base de l'article ; coûts de
l'éq. 1, sans devise.

```text
GET /health → 200 {"status": "ok" | "degrade", "model_version": str | null}                         (5 s)

POST /v1/proposals {"company_id": int, "product_ids": [int, … 1 à 100], "date": "AAAA-MM-JJ"}       (délai réglé)
→ 200 {"model_version": str,
       "proposals": [{"proposal_id": str (UUID), "product_id": int, "supplier_id": int (res.partner),
                      "quantity": nombre ≥ 0, "confidence": nombre dans [0, 1],
                      "trajectories": int ≥ 1, "horizon_days": int ≥ 1,
                      "b0": {"min": nombre ≥ 0, "max": nombre ≥ 0},
                      "options": [{"option": "agent" | "b1" | "b0" | "optimum", "quantity": nombre ≥ 0,
                                   "expected_cost": nombre ≥ 0, "ci_low": nombre, "ci_high": nombre,
                                   "service_level": nombre dans [0, 1]}, …]}, …],
       "skipped": [{"product_id": int, "reason": str}, …]}

POST /v1/decisions {"proposal_id": UUID, "odoo_proposal_id": int, "company_id": int,                (15 s)
                    "decision": "validee" | "modifiee" | "rejetee", "final_quantity": nombre ≥ 0,
                    "reason": str | null (≤ 1 000), "user_login": str,
                    "decided_at": "AAAA-MM-JJTHH:MM:SSZ", "model_version": str}
→ 201 {"decision_id": int} ; 200 si la même décision est déjà enregistrée ;
  404 proposition inconnue ; 409 une autre décision existe déjà pour elle

POST /v1/whatif {"proposal_id": UUID, "quantity": nombre ≥ 0}                                        (15 s)
→ 200 {"quantity", "expected_cost", "ci_low", "ci_high", "service_level", "trajectories"} ; 404 inconnue
```

`options` contient toujours `agent`, `b1` et `b0` ; `optimum` seulement si le service le connaît. Une réponse d'une
autre forme est refusée en bloc (« Erreur du service des propositions (code N). »). Un élément est refusé seul,
nommé dans le message du passage, si son article n'a pas été demandé ou revient deux fois, si son fournisseur n'est
pas un fournisseur de l'article pour la société, si un nombre est hors de son domaine ou si
`ci_low ≤ expected_cost ≤ ci_high` est faux, s'il manque `agent`, `b1` ou `b0` ou qu'une option revient deux fois,
si `proposal_id` n'est pas un UUID, ou si la quantité de l'agent diffère de `quantity`. Les messages d'erreur sont
ceux du copilote, avec « service des propositions » ; 404, 409 et 422 relaient le détail du service.

### Tableau de bord

Calculé à chaque ouverture sur les propositions des sociétés actives de l'utilisateur : nombre et part de chaque
état ; coût attendu et taux de service moyens de chaque option, sur les propositions qui comparent les quatre
options ; calibration sur les propositions dont l'optimum est connu (coût positif) : corrélation de rang de
Spearman entre la confiance et l'écart à l'optimum (coût de l'agent ÷ coût optimal − 1), calculée à partir de 30
propositions seulement (`MIN_SPEARMAN` ; en dessous, « Corrélation affichée à partir de 30 propositions (n = 3). »),
« non calculable » si une série est constante, et un tableau par confiance (« 60 % · 3 sur 5 », nombre, écart moyen,
part des propositions à moins de 5 % de l'optimum, part validée telle quelle parmi les propositions décidées). Les
coûts sont dans la devise des sociétés actives si elles n'en ont qu'une ; sinon, sans devise, avec « Sociétés de
devises différentes : montants sans devise. ».

### Tests

```powershell
docker compose -f ../odoo/docker-compose.yml run --rm odoo odoo -d mizan_sb_test -i mizan_copilot,mizan_smart_buyer --test-enable --test-tags /mizan_copilot,/mizan_smart_buyer
docker compose -f ../odoo/docker-compose.yml exec -T db dropdb -U odoo --if-exists --force mizan_sb_test
```

Le service est simulé par `_request_handler` (`mizan_smart_buyer/tests/common.py`) : aucune requête ne sort. Les
vérifications d'une réponse (`models/rl_client.py`) et la corrélation de Spearman sont des fonctions pures, testées
sans base. Le job `odoo` de la CI installe les deux add-ons sur une base vierge et lance leurs tests ; le formulaire
et le tableau de bord se vérifient à l'écran.
