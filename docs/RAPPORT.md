# Combien commander, et pour quel coût ? Du Min-Max à l'agent, dans Odoo

Rapport de projet, 19 décembre 2026

## Résumé

L'application *Demand Planning* répond à une seule question : **combien commander, et combien cela va-t-il coûter ?** Elle propose quatre
méthodes, de la plus simple à la plus élaborée. Chacune corrige une limite de la précédente, et toutes partagent la même demande, les mêmes
délais de livraison et les mêmes coûts.

| Étape | Méthode | Ce qu'elle apporte | Sa limite |
|---|---|---|---|
| 1 | Manuelle | une personne saisit un Min et un Max | rien ne suit les ventes |
| 2 | Historique des ventes | Min et Max calculés à partir de la moyenne des ventes | ignore la tendance et les saisons |
| 3 | Prévision de la demande | Min et Max calculés à partir de ventes prévues | croit le délai promis, ignore les coûts |
| 4 | Option « coûts et délais réels » | les deux méthodes précédentes utilisent les coûts et les délais observés | les niveaux restent fixes pendant un mois |
| 5 | Apprentissage par renforcement | un agent (DQN ou PPO) choisit une quantité chaque jour | plus complexe, et ne s'explique pas par une formule |

Deux comparaisons ont été faites sur les mêmes six mois.

**Première évaluation, à l'aveugle.** Les agents contre un Min-Max réglé une seule fois, sur des mois que personne n'avait vus :

| Coût par jour, 10 composants | Délais observés | Délais plus irréguliers |
|---|---|---|
| Min-Max (s, S) réglé | 34,56 | 85,48 |
| DQN | 19,89 (−42 %) | 25,64 (−70 %) |
| PPO | 19,44 (−44 %) | 54,05 (−37 %) |

**Comparaison supplémentaire, non aveugle.** Les méthodes de l'application, recalculées chaque mois comme elle le fait, sur ces mêmes mois :

| Coût par jour, délais observés | 10 composants | sans les vis |
|---|---|---|
| Historique des ventes | 598,65 | 42,14 |
| Historique + coûts et délais réels | 31,39 | 18,22 |
| Prévision de la demande | 577,51 | 56,28 |
| Prévision + coûts et délais réels | 28,00 | **15,89** |
| DQN | 19,89 | 18,85 |
| PPO | **19,44** | 16,79 |

Nos conclusions :

- **le gain le plus important ne vient pas des agents, mais des coûts et des délais réels** : ils font passer l'historique des ventes de 598,65 à
  31,39 par jour ;
- sur les 10 composants, les agents restent les moins chers. Cette avance vient d'un seul produit, les vis, que leur règle fait commander
  environ deux jours sur trois. Sans elles, une prévision avec les coûts et les délais réels coûte un peu moins que les agents ;
- l'avantage des agents sur le tube d'acier, qui dominait la première évaluation, disparaît quand le Min-Max est recalculé chaque mois :
  1,82 contre 1,88 pour PPO ;
- quand les délais deviennent plus irréguliers, DQN garde l'avantage ;
- une méthode simple est recommandée pour 8 composants sur 10, un agent pour 2.

## 1. Problème

Une entreprise achète des composants à des fournisseurs dont les délais varient. Pour chaque composant, elle doit choisir quand commander et
combien. Trois coûts s'opposent :

- le **stockage** : 20 % du coût du produit par an, pour chaque unité en stock ;
- la **rupture** : 5,00 par unité demandée et absente du stock ;
- la **commande** : 20,00 par commande passée.

Les données sont celles d'une entreprise de démonstration : 10 composants, 3 fournisseurs, 3 ans de ventes et 2 ans de
réceptions, générés par le module `demand_demo_data`. Les montants sont en dollars, la devise de cette base.

## 2. Une seule application

Le projet a été construit en deux moitiés. La première prévoyait les ventes et calculait un Min et un Max, avec un taux de service et le délai
*promis*. La seconde entraînait des agents avec les coûts et les délais *réels*. Elles répondaient à la même question sans utiliser les mêmes données.

Elles forment maintenant un seul parcours, qui est aussi l'ordre des menus et de la page de chaque produit :

**Demande → Fournisseurs et coûts → Décision → Commandes → Résultats**

- La **demande**, les **délais** et les **coûts** sont lus au même endroit par toutes les méthodes.
- La **décision** est la seule étape qui change d'une méthode à l'autre.
- Les **commandes** passent toutes par le mécanisme standard d'Odoo.
- Les **résultats** comparent toutes les méthodes dans le même simulateur.

Les agents n'utilisent pas les modèles de prévision de la première moitié : ils ont leur propre prévision, celle avec laquelle ils ont été entraînés.
La changer aurait rendu leur évaluation caduque.

Tout le code se trouve dans le module Odoo `stock_demand_forecast`.

| Élément | Rôle | Fichiers |
|---|---|---|
| Données | demande par jour, stock, commandes en cours, délais, coûts | `models/product_replenishment_data.py` |
| Prévisions, Min et Max | modèles de prévision, formules avec ou sans les coûts et délais réels | `models/demand_forecast_model.py`, `models/stock_orderpoint.py`, `tools/stock_levels.py` |
| Jeu de données | découpage des périodes, prévisions sans regarder le futur | `tools/replenishment_dataset.py` |
| Simulateur | environnement Gymnasium, sans dépendance à Odoo | `rl/environment.py` |
| Agents | DQN et PPO, avec Stable-Baselines3 et PyTorch | `rl/training.py` |
| Politiques statiques et évaluation | (s, Q), (s, S), réglage, comparaison | `rl/policies.py`, `rl/evaluation.py` |
| Coût de chaque méthode | estimation, comparaison recalculée chaque mois, recommandation | `models/replenishment_estimate.py`, `models/replenishment_monthly.py` |
| Décisions et commandes | travail quotidien, demandes de prix, confirmation | `models/replenishment_decision.py` |
| Écrans | vue d'ensemble, page du produit, décisions, comparaisons | `views/`, `static/src/` |

Les entraînements, les évaluations et les décisions s'exécutent dans un processus séparé : Odoo reste disponible pendant ce temps.

## 3. Les étapes, de la plus simple à l'agent

### 3.1 Min et Max saisis à la main

C'est la politique Min-Max d'Odoo, notée (s, S) : quand le stock atteint *s* ou passe dessous, on commande de quoi remonter à *S*.

**Limite :** les niveaux ne changent que si quelqu'un y pense.

### 3.2 Historique des ventes

Les niveaux sont calculés à partir de la moyenne des ventes, puis recalculés chaque mois :

- Min = demande pendant le délai + stock de sécurité ;
- Max = Min + demande jusqu'à la commande suivante ;
- stock de sécurité = z × σ × √L, où σ est l'écart-type de la demande d'un jour, L le délai et z le coefficient du taux de service (95 %).

La demande d'un composant vient des ventes des produits qui le contiennent.

**Limite :** une moyenne est toujours en retard sur une demande qui monte ou qui suit les saisons.

### 3.3 Prévision de la demande

Un modèle prévoit les ventes : régression linéaire avec saisons, lissage exponentiel, demande intermittente. Trois autres modèles apprennent par essais et erreurs.
Deux d'entre eux ne font que prévoir des ventes ; le troisième choisit directement un Min et un Max. Ils s'appelaient « RL: … » et ont été renommés
*Strategy Mix (Bandit)*, *Trial-and-Error Forecast (Policy Gradient)* et *Learnt Min/Max (Q-Learning)*, pour ne pas être confondus avec les agents.

**Limite :** la formule croit le délai promis par le fournisseur, et ne sait pas ce que coûte une erreur.

### 3.4 Coûts et délais réels

Une option, désactivée par défaut, donne aux deux méthodes précédentes ce que les agents utilisent déjà :

- **le taux de service vient des coûts** : p·D / (p·D + h·Q), où p est le coût d'une unité manquante, D la demande par jour, h le coût de stockage d'une
  unité par jour et Q la quantité commandée à chaque cycle. Il reste entre 50 % et 99,9 % ;
- **le stock de sécurité couvre aussi les retards** : z × √(L·σ_demande² + d²·σ_délai²), avec les délais observés, ou le délai promis s'il y a moins de
  5 réceptions.

L'application explique en toutes lettres les coûts et les délais utilisés, et ce qui change par rapport à la formule d'origine.

**Limites :** les niveaux restent fixes entre deux calculs. Le coût de commande n'est pas pris en compte : la fréquence des commandes est un réglage. Cette limite
pèse lourd dans les résultats des vis (section 6.5).

### 3.5 Un agent qui décide chaque jour

Il n'y a plus de Min ni de Max. Chaque jour, l'agent regarde le stock, les commandes en cours, la demande récente et les délais, puis choisit une
quantité. Il a appris dans un simulateur à réduire la somme des trois coûts.

**Limites :** il faut l'entraîner pour chaque produit acheté, et il ne s'explique pas par une formule. L'application montre ce qu'il a vu et ce qu'il a choisi.

## 4. Le simulateur et les agents

### 4.1 L'environnement

Une journée simulée se déroule ainsi : l'agent décide, les livraisons du jour arrivent, la demande est servie, puis les coûts sont payés. Une
demande non servie est perdue.

**État** : 18 nombres, rapportés à la demande moyenne du produit.

| Groupe | Contenu |
|---|---|
| Stock | quantité en stock, stock + commandes, nombre de jours couverts |
| Commandes en cours | quantité en retard, quantités attendues par tranche de dates (5 tranches) |
| Demande | moyennes sur 7 et 28 jours, variabilité, prévision |
| Délais | moyenne et écart-type des délais observés |
| Calendrier | jour de la semaine et saison, sous forme de sinus et de cosinus |

**Action** : 8 choix, soit ne rien commander, soit commander 0,25 à 2 fois la quantité économique de commande, sans passer sous le minimum du
fournisseur.

**Récompense** : l'opposé du coût du jour (stockage + rupture + commande), multiplié par une constante. Le prix d'achat n'y figure pas :
toutes les politiques achètent ce qui est consommé.

**Hasard** : pendant l'entraînement, la demande est rééchantillonnée parmi les mêmes jours de la semaine des semaines voisines, et
chaque commande reçoit un délai tiré parmi ceux réellement observés.

### 4.2 Les agents

| | DQN | PPO |
|---|---|---|
| Principe | apprend la valeur de chaque action | apprend directement la politique |
| Durée d'entraînement | 120 000 jours simulés | 200 000 jours simulés |
| Réseau | 2 couches de 64 neurones | 2 couches de 64 neurones |

Un agent est entraîné pour chaque produit. Les réglages ont été choisis sur la période de validation, dans la partie 2 du projet,
et n'ont plus changé depuis.

### 4.3 De la décision à la commande

Une action planifiée s'exécute chaque jour à 3 h :

1. Elle lit l'état réel du produit : stock, commandes en cours (demandes de prix comprises), demande récente, délais observés.
2. Elle le transforme avec **le même code que l'entraînement** (`ReplenishmentEnv.observe`) et interroge l'agent.
3. Elle enregistre la décision : état vu, quantité, agent, date, commande obtenue.
4. Elle transmet la quantité au mécanisme standard d'Odoo (`stock.rule`), qui choisit le fournisseur, le prix et la date prévue,
   et regroupe les produits d'un même fournisseur dans une demande de prix.
5. Si l'option est activée, elle confirme la demande de prix, sauf si son montant dépasse la limite fixée. L'option est désactivée par défaut.

Les protections suivantes sont testées :

- **Pas de doublon** : la base de données n'accepte qu'une décision par produit, entrepôt et jour.
- **Pas de double gestion** : le planificateur Min/Max d'Odoo ignore les produits confiés à un agent.
- **Erreurs isolées** : un fournisseur ou un agent manquant est signalé sur le produit, et les autres produits sont commandés.
- **Agent peu fiable** : si l'agent ne commandait rien même avec un stock vide, le Min-Max réglé décide à sa place.

## 5. Méthode d'évaluation

### 5.1 Première évaluation

**Découpage du temps**

| Période | Dates | Usage |
|---|---|---|
| Entraînement | 16/01/2024 – 17/12/2025 | apprentissage des agents, réglage des politiques statiques |
| Validation | 18/12/2025 – 17/06/2026 | choix des réglages des agents |
| **Test** | **18/06/2026 – 17/12/2026** | **comparaison finale, une seule fois** |

Le protocole a été écrit dans `docs/PROGRESS.md` avant tout calcul sur la période de test. **Aucun entraînement ni réglage n'a été fait
après avoir vu les résultats.**

**Politiques comparées**

- **(s, Q)** : commander une quantité fixe sous le seuil *s*.
- **(s, S)** : le Min-Max d'Odoo. C'est la référence.
- **Min-Max usuel** : les niveaux de la formule du module, sans réglage, calculés avec le délai promis par le fournisseur.
- **Q-learning tabulaire** : la méthode qui existait déjà dans le module. Elle choisit un Min et un Max.
- **DQN** et **PPO**.

**Équité**

- Toutes les politiques affrontent la même demande réelle, les mêmes coûts et les mêmes 300 tirages de délais.
- (s, Q) et (s, S) sont réglées par une même recherche, dans le simulateur des agents et sur la même période d'entraînement.
- Chaque méthode apprise est entraînée avec 5 graines aléatoires. Toutes comptent, aucune n'est choisie.

**Scénario perturbé** : les délais s'écartent deux fois plus de leur moyenne, et une commande sur dix prend en plus un délai moyen entier.
Aucune politique n'est réentraînée ni réglée pour ce scénario.

**Incertitude** : chaque écart avec le Min-Max a un intervalle à 95 %, qui tient compte des délais et des entraînements. Si l'intervalle contient
zéro, nous écrivons « pas de différence claire ».

### 5.2 Comparaison supplémentaire

La première évaluation avait une limite : le Min-Max n'y était jamais recalculé, alors qu'Odoo le permet. La seconde comparaison ajoute cinq politiques, sur les mêmes six mois :

- l'historique des ventes et la prévision de la demande, chacun avec la formule d'origine puis avec les coûts et les délais réels ;
- le Min-Max réglé de nouveau chaque mois dans le simulateur.

Les niveaux sont calculés le 18 juin, puis le 1er de chaque mois, **uniquement avec les ventes et les réceptions antérieures à cette date**. Un test
le vérifie : ajouter des ventes énormes et des retards après la date ne change aucun niveau. Les réglages sont ceux de l'application, aucun n'a été
cherché. La demande, les coûts, les 300 tirages de délais et la référence sont ceux de la première évaluation. Les agents n'ont été ni réentraînés ni rejoués.

**Ce n'est pas un test à l'aveugle.** Les résultats des six mois étaient connus quand cette comparaison a été conçue. Les règles ont été écrites dans
`docs/PROGRESS.md` avant le calcul, le code a été essayé sur la période de validation, puis la comparaison a été exécutée une seule fois. Rien n'a été modifié ensuite.

**Recommandation.** Pour chaque produit, la méthode la plus simple qui n'est pas nettement plus chère que la moins chère. « Nettement » veut dire : plus que
l'incertitude à 95 % et plus que 5 %. L'application ne change jamais une méthode d'elle-même.

## 6. Résultats

Les sections 6.1 à 6.3 sont celles de la première évaluation, sans changement.

### 6.1 Ensemble des 10 composants

Coûts par jour. La demande servie est la moyenne des produits ; le stock moyen est en valeur.

**Délais observés**

| Politique | Coût total | Stockage | Rupture | Commande | Demande servie | Stock moyen | Commandes | Écart-type (délais) | Écart-type (graines) |
|---|---|---|---|---|---|---|---|---|---|
| (s, Q) réglée | 31,93 | 8,62 | 16,98 | 6,33 | 98,8 % | 15 731 | 58 | 5,14 | – |
| **(s, S) réglée** | **34,56** | 8,54 | 19,68 | 6,34 | 98,6 % | 15 585 | 58 | 4,26 | – |
| Min-Max usuel | 652,09 | 5,52 | 633,03 | 13,54 | 90,7 % | 10 067 | 124 | 49,21 | – |
| Q-learning | 560,11 | 5,14 | 539,31 | 15,66 | 91,1 % | 9 384 | 143 | 44,08 | 2,84 |
| DQN | 19,89 | 9,56 | 2,41 | 7,92 | 99,9 % | 17 451 | 72 | 3,06 | 1,17 |
| PPO | 19,44 | 9,60 | 4,38 | 5,46 | 99,8 % | 17 517 | 50 | 5,56 | 1,83 |

Écart avec (s, S), par jour : DQN −14,67 ± 2,07 ; PPO −15,12 ± 2,56 ; (s, Q) −2,63 ± 0,74.

**Délais plus irréguliers**

| Politique | Coût total | Stockage | Rupture | Commande | Demande servie | Stock moyen | Commandes | Écart-type (délais) | Écart-type (graines) |
|---|---|---|---|---|---|---|---|---|---|
| (s, Q) réglée | 97,55 | 8,48 | 83,41 | 5,66 | 96,6 % | 15 484 | 52 | 74,46 | – |
| **(s, S) réglée** | **85,48** | 8,49 | 71,34 | 5,66 | 96,7 % | 15 489 | 52 | 68,84 | – |
| Min-Max usuel | 622,46 | 6,00 | 605,41 | 11,05 | 88,8 % | 10 948 | 101 | 80,90 | – |
| Q-learning | 563,64 | 5,73 | 545,28 | 12,62 | 88,3 % | 10 463 | 116 | 73,31 | 1,31 |
| DQN | 25,64 | 9,76 | 8,39 | 7,49 | 99,4 % | 17 814 | 69 | 8,44 | 3,22 |
| PPO | 54,05 | 8,97 | 40,18 | 4,90 | 98,4 % | 16 376 | 45 | 46,30 | 22,14 |

Écart avec (s, S), par jour : DQN −59,84 ± 8,60 ; PPO −31,43 ± 27,68 ; (s, Q) +12,07 ± 11,00.

### 6.2 Par produit, délais observés

Coût par jour. **Gras** : moins cher que (s, S). *Italique* : plus cher. Sans marque : pas de différence claire.

| Composant | (s, S) | (s, Q) | Q-learning | DQN | PPO |
|---|---|---|---|---|---|
| Panneau de bambou | 4,83 | **4,38** | *32,19* | 5,21 | 5,44 |
| Coussin | 4,09 | 3,98 | *8,85* | **1,83** | **1,77** |
| Abat-jour | 1,02 | **1,00** | *6,88* | *1,10* | 1,09 |
| Module LED | 1,12 | *1,28* | *10,24* | *1,32* | *1,23* |
| Serrure | 0,53 | *0,56* | *0,80* | 0,45 | **0,40** |
| Vis | 0,80 | **0,79** | *477,74* | *1,05* | 2,65 |
| Équerre en acier | 1,49 | *1,50* | **1,34** | *1,69* | 1,49 |
| Pied en acier | 1,42 | **1,30** | *2,22* | *1,60* | **1,32** |
| Tôle d'acier | 2,61 | *2,74* | **2,36** | 3,22 | **2,18** |
| Tube d'acier | 16,66 | **14,41** | *17,48* | **2,40** | **1,88** |

| Face à (s, S), nombre de produits | Moins cher | Pas de différence claire | Plus cher |
|---|---|---|---|
| DQN, délais observés | 2 | 3 | 5 |
| PPO, délais observés | 5 | 4 | 1 |
| DQN, délais irréguliers | 7 | 3 | 0 |
| PPO, délais irréguliers | 3 | 7 | 0 |

### 6.3 Explication

**Le total est dominé par deux produits dont la demande a augmenté.** Le tableau donne la demande par jour.

| Composant | Dernière année d'entraînement | Fin de la période de test | Rupture de (s, S) |
|---|---|---|---|
| Tube d'acier | 28 | 57 | 91 % du coût ; presque tout en octobre-décembre |
| Coussin | 7,0 | 10,3 | 73 % du coût, en hausse mois après mois |

Pour le tube, la cause est le lancement d'un nouveau produit, le bras double écran, dans les dix dernières semaines. Le seuil réglé
(309) couvrait 11 jours de demande, puis seulement 5 à 6 jours, pour un délai d'environ 7 jours. Les agents
voient la demande récente et commandent plus.

| Coût par jour, délais observés | (s, S) | DQN | PPO |
|---|---|---|---|
| 10 produits | 34,56 | 19,89 | 19,44 |
| sans le tube | 17,90 | 17,49 | 17,57 |
| sans le tube ni le coussin | **13,81** | 15,66 | 15,79 |

**Sur les 8 autres produits, le Min-Max réglé est donc moins cher en moyenne.** Pour le module LED et l'abat-jour, dont la demande est stable, il
sert déjà toute la demande : il n'y a rien à gagner en s'adaptant. Deux raisons probables s'ajoutent : les agents ne choisissent qu'entre
8 quantités, et il est plus facile de régler deux niveaux que d'entraîner un réseau.

**Délais irréguliers.** Le Min-Max a été réglé au plus juste pour les délais connus. DQN garde en général un peu plus de stock, ce qui coûte peu et
le protège. L'essentiel de l'écart total vient des vis (37,43 par jour pour (s, S), 2,56 pour DQN) et du tube. Sans ces deux produits, DQN
reste moins cher : 20,60 contre 30,33.

**PPO est instable pour les vis.** Selon la graine, son coût va de 2,75 à 50,29 par jour dans le scénario perturbé. Cela explique
presque tout son écart-type de 22,14. DQN est le choix le plus sûr si les délais peuvent se dégrader.

**Le Min-Max usuel et le Q-learning sont très mauvais ici**, pour une raison précise : ils se fient au délai *promis*
(10 jours pour les vis), alors que les livraisons en prennent 17 en moyenne. De plus, la pénalité de 5,00 par unité manquante est énorme pour une vis qui
coûte 0,045. Battre ces deux méthodes n'est donc pas une preuve de qualité. C'est pour cela que la référence est un Min-Max réglé. Quand le
fournisseur est ponctuel (tôle, équerre), le Q-learning bat même le Min-Max réglé.

### 6.4 Comparaison supplémentaire : toutes les méthodes

**Délais observés**, coût par jour

| Politique | Coût total | Stockage | Rupture | Commande | Demande servie | Stock moyen | Commandes | Écart avec (s, S) |
|---|---|---|---|---|---|---|---|---|
| Historique des ventes | 598,65 | 6,21 | 578,79 | 13,66 | 93,2 % | 11 327 | 125 | +564,09 ± 5,12 |
| Historique + coûts et délais réels | 31,39 | 8,68 | 3,37 | 19,34 | 99,8 % | 15 844 | 177 | −3,17 ± 0,57 |
| Prévision de la demande | 577,51 | 5,48 | 559,10 | 12,93 | 92,2 % | 10 007 | 118 | +542,95 ± 5,32 |
| Prévision + coûts et délais réels | 28,00 | 8,22 | 1,88 | 17,90 | 99,9 % | 15 001 | 164 | −6,56 ± 0,46 |
| *DQN (première évaluation)* | 19,89 | 9,56 | 2,41 | 7,92 | 99,9 % | 17 451 | 72 | −14,67 ± 2,07 |
| *PPO (première évaluation)* | 19,44 | 9,60 | 4,38 | 5,46 | 99,8 % | 17 517 | 50 | −15,12 ± 2,56 |
| *(s, S) réglée une fois : référence* | 34,56 | 8,54 | 19,68 | 6,34 | 98,6 % | 15 585 | 58 | – |
| (s, S) réglée chaque mois | 26,01 | 8,52 | 11,38 | 6,10 | 99,5 % | 15 555 | 56 | −8,55 ± 0,71 |

**Délais plus irréguliers**, coût par jour

| Politique | Coût total | Demande servie | Écart avec (s, S) |
|---|---|---|---|
| Historique des ventes | 567,28 | 91,0 % | +481,80 ± 11,24 |
| Historique + coûts et délais réels | 43,14 | 98,5 % | −42,34 ± 7,89 |
| Prévision de la demande | 569,05 | 90,2 % | +483,56 ± 11,53 |
| Prévision + coûts et délais réels | 41,65 | 98,4 % | −43,84 ± 7,89 |
| *DQN (première évaluation)* | 25,64 | 99,4 % | −59,84 ± 8,60 |
| *PPO (première évaluation)* | 54,05 | 98,4 % | −31,43 ± 27,68 |
| *(s, S) réglée une fois : référence* | 85,48 | 96,7 % | – |
| (s, S) réglée chaque mois | 107,35 | 97,6 % | +21,87 ± 11,92 |

**Par composant, délais observés.** **Gras** : la moins chère des méthodes que l'application propose.

| Composant | Historique | Historique + coûts | Prévision | Prévision + coûts | DQN | PPO | (s, S) réglée une fois | (s, S) chaque mois |
|---|---|---|---|---|---|---|---|---|
| Panneau de bambou | 12,63 | 5,77 | 24,89 | **4,31** | 5,21 | 5,44 | 4,83 | 8,32 |
| Coussin | 6,32 | 1,93 | 4,73 | **1,65** | 1,83 | 1,77 | 4,09 | 1,68 |
| Abat-jour | 5,01 | 1,09 | 5,62 | 1,09 | 1,10 | **1,09** | 1,02 | 1,02 |
| Module LED | 8,71 | 1,23 | 9,22 | 1,26 | 1,32 | **1,23** | 1,12 | 1,16 |
| Serrure | 0,88 | 0,57 | 2,16 | 0,76 | 0,45 | **0,40** | 0,53 | 0,45 |
| Vis | 556,51 | 13,17 | 521,23 | 12,10 | **1,05** | 2,65 | 0,80 | 0,82 |
| Équerre en acier | **1,31** | 1,45 | 1,37 | 1,52 | 1,69 | 1,49 | 1,49 | 1,54 |
| Pied en acier | 1,54 | 1,77 | 1,39 | **1,25** | 1,60 | 1,32 | 1,42 | 1,29 |
| Tôle d'acier | 2,30 | 2,58 | **1,93** | 2,16 | 3,22 | 2,18 | 2,61 | 2,33 |
| Tube d'acier | 3,45 | **1,82** | 4,99 | 1,89 | 2,40 | 1,88 | 16,66 | 7,40 |

### 6.5 Ce que cela change

**Les coûts et les délais réels sont le progrès principal.** Pour 7 composants sur 10, ils réduisent le coût des deux méthodes. Les exceptions sont trois
pièces d'un fournisseur ponctuel (7,1 jours en moyenne pour 7 promis) : l'équerre, la tôle et le pied. La formule d'origine y suffit souvent, et la sécurité ajoutée coûte un peu plus qu'elle ne
rapporte ; seule la prévision du pied y gagne.

**Recalculer chaque mois suffit pour le tube d'acier.** La première évaluation montrait un Min-Max à 16,66 par jour contre 1,88 pour PPO. Ce n'était pas
une limite du Min-Max, mais du fait de ne jamais le recalculer. Avec l'historique, les coûts et les délais réels, il coûte 1,82.

**L'avance des agents vient des vis.** Leur règle demande un réapprovisionnement chaque jour. Max dépasse donc à peine Min, et les méthodes simples avec les coûts passent
109 à 119 commandes en 183 jours, contre 3 ou 4 pour les agents : c'est presque tout leur coût de 12 à 13 par jour. Les agents, eux, choisissent la taille de leurs commandes. Un cycle plus
long réduirait sans doute cet écart. Nous ne l'avons pas essayé : choisir un réglage après avoir vu les résultats aurait faussé la comparaison.

| Coût par jour, délais observés | Historique + coûts | Prévision + coûts | DQN | PPO |
|---|---|---|---|---|
| 10 composants | 31,39 | 28,00 | 19,89 | 19,44 |
| sans les vis | 18,22 | **15,89** | 18,85 | 16,79 |

**Quand les délais deviennent plus irréguliers, DQN reste le meilleur**, même sans les vis : 23,08, contre 30,94 pour la prévision avec les coûts et 31,16 pour PPO.

**Régler le Min-Max chaque mois n'aide pas toujours.** Il fait mieux avec les délais observés (26,01 contre 34,56), mais moins bien avec des délais plus irréguliers (107,35 contre
85,48), surtout à cause des vis : un réglage au plus juste est fragile.

### 6.6 Méthode recommandée pour chaque composant

| Composant | Recommandation | Raison |
|---|---|---|
| Panneau de bambou | Prévision + coûts et délais réels | 4,31 par jour ; la meilleure méthode plus simple coûte 5,77 |
| Coussin | Historique + coûts et délais réels | 1,93 ; la prévision fait 1,65, mais l'écart est incertain |
| Abat-jour | Historique + coûts et délais réels | 1,09, autant que PPO |
| Module LED | Historique + coûts et délais réels | 1,23, autant que PPO |
| Serrure | Agent PPO | 0,40 ; la meilleure méthode plus simple coûte 0,57 |
| Vis | Agent DQN | 1,05 ; la meilleure méthode plus simple coûte 12,10 |
| Équerre en acier | Historique des ventes | la plus simple et la moins chère : 1,31 |
| Pied en acier | Prévision + coûts et délais réels | 1,25 ; la meilleure méthode plus simple coûte 1,39 |
| Tôle d'acier | Prévision de la demande | 1,93 ; l'historique coûte 2,30 |
| Tube d'acier | Historique + coûts et délais réels | 1,82 ; l'historique seul coûte 3,45 |

Deux réserves. Pour les vis, la recommandation dépend du réglage quotidien décrit plus haut. Pour la serrure, l'agent en service ne commande parfois rien même avec un stock
vide : dans Odoo, le Min-Max de secours le remplace alors.

### 6.7 Démonstration dans Odoo

Le 19 décembre 2026, quatre composants ont été confiés à leur agent PPO dans la base `db` :

| Composant | Stock | Décision | Commande |
|---|---|---|---|
| Module LED | 0 | 718 (agent) | P00157, Global Parts, **confirmé automatiquement** (3 726,00, limite fixée à 4 000) |
| Serrure | 40 | 964 (Min-Max de secours, agent peu fiable) | P00157 |
| Tube d'acier | 150 | 716 (agent) | P00158, Atlas Steel, **à confirmer par une personne** (8 186,85, au-dessus de la limite) |
| Tôle d'acier | 80 | 1 360 (agent) | P00158 |

Une deuxième exécution n'a rien commandé. Le planificateur standard, lancé avec un minimum volontairement énorme, a commandé un produit
témoin et aucun produit des agents. La confirmation automatique a ensuite été désactivée.

## 7. Limites

1. **La comparaison supplémentaire n'est pas aveugle.** Les six mois avaient déjà été vus. Elle devrait être refaite sur de nouvelles données avant de servir de preuve.
   Les recommandations reposent sur ces mêmes mois.
2. **Une seule histoire de demande.** Les 300 simulations ne font varier que les délais. Les intervalles ne disent rien d'une autre demande, et ceux des
   méthodes simples paraissent donc très étroits.
3. **Peu de délais observés** : 13 ou 14 réceptions par fournisseur pendant la période de test, retirées au hasard 300 fois. Les produits d'un même fournisseur
   partagent ces délais.
4. **Données de démonstration.** Les ventes, les livraisons et le changement d'octobre sont générés, pas observés.
5. **Coûts uniformes.** La même pénalité de 5,00 pour une vis et pour un panneau n'est pas réaliste et pèse beaucoup dans les totaux.
6. **Angles morts.** L'agent PPO de la serrure, et celui des vis dans certaines situations, ne commandent rien même avec un stock vide. Dans Odoo, le
   Min-Max réglé les remplace ; dans l'évaluation, ils jouent seuls (2 % et 7 % des jours).
7. **Beaucoup de comparaisons.** Avec un intervalle à 95 % et 10 produits, un verdict isolé peut être dû au hasard.
8. **Un agent par produit**, sans remise sur quantité, ni commande groupée, ni limite de budget ou d'entrepôt. Le stock lu ne déduit pas les réservations.
9. **Le coût de commande est absent de la formule.** L'option utilise les coûts de stockage et de rupture, mais la fréquence des commandes reste un réglage.
10. **Produits fabriqués et périssables.** Les agents ne décident que des achats. Le coût des produits à durée de vie courte n'est pas estimé, car le simulateur ne fait pas
    périmer le stock : l'application affiche « not available ».

## 8. Conclusion

Les deux moitiés du projet forment une seule application : les mêmes données, une décision, des commandes, et une mesure commune du coût.

L'ordre des méthodes est aussi celui dans lequel nous conseillons de les essayer. Calculer le Min et le Max à partir des ventes, avec les **coûts et les délais réels**, apporte
presque tout le gain et s'explique en une phrase. Une prévision aide quand la demande monte ou suit les saisons. Un agent se justifie quand les
délais sont très irréguliers, ou quand la taille des commandes compte beaucoup, comme pour les vis.

La première évaluation laissait croire que les agents divisaient presque les coûts par deux. La comparaison supplémentaire montre qu'une grande partie de cet écart venait d'un
Min-Max jamais recalculé. C'est le résultat le plus utile de ce travail : avant de choisir une méthode complexe, il faut bien utiliser la méthode simple.
