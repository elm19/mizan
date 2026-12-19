# Réapprovisionnement par apprentissage par renforcement dans Odoo

Rapport de projet, 19 décembre 2026

## Résumé

Deux agents d'apprentissage par renforcement, DQN et PPO, décident chaque jour des quantités à acheter à partir de
l'état réel d'Odoo. Leurs décisions deviennent des demandes de prix, puis, si l'entreprise l'autorise, des bons de
commande. Ils sont comparés à la politique statique Min-Max sur six mois qui n'ont servi ni à l'entraînement ni au choix des réglages.

| Coût par jour, 10 composants | Délais observés | Délais plus irréguliers |
|---|---|---|
| Min-Max (s, S) réglé | 34,56 | 85,48 |
| DQN | 19,89 (−42 %) | 25,64 (−70 %) |
| PPO | 19,44 (−44 %) | 54,05 (−37 %) |

**Ces totaux ne suffisent pas pour conclure.** Avec les délais observés, presque tout l'écart vient d'un seul produit, le
tube d'acier, dont la demande double en octobre. Sans lui, les trois politiques se valent : 17,90 pour le Min-Max, 17,49
pour DQN et 17,57 pour PPO. Nos conclusions sont les suivantes :

- quand la demande change de niveau, les agents s'adaptent, alors qu'un Min-Max fixe tombe en rupture ;
- quand la demande est stable, un Min-Max bien réglé fait aussi bien ou mieux, et il est bien plus simple ;
- quand les délais deviennent plus irréguliers, DQN est moins cher pour 7 produits sur 10 et n'est plus cher pour aucun ;
- nous n'avons pas comparé les agents à un Min-Max recalculé régulièrement. Une partie de leur avantage pourrait
  alors disparaître.

## 1. Problème

Une entreprise achète des composants à des fournisseurs dont les délais varient. Chaque jour et pour chaque composant, elle
doit choisir une quantité à commander, éventuellement nulle. Trois coûts s'opposent :

- le **stockage** : 20 % du coût du produit par an, pour chaque unité en stock ;
- la **rupture** : 5,00 par unité demandée et absente du stock ;
- la **commande** : 20,00 par commande passée.

La méthode habituelle, celle d'Odoo, est une politique Min-Max (s, S) : quand le stock passe sous *s*, on commande de quoi
remonter à *S*. Ces deux niveaux sont fixes. La question est de savoir si un agent qui observe la demande et les délais fait
mieux.

Les données sont celles d'une entreprise de démonstration : 10 composants, 3 fournisseurs, 3 ans de ventes et 2 ans de
réceptions, générés par le module `demand_demo_data`. Les montants sont en dollars, la devise de cette base.

## 2. Architecture

Tout le code se trouve dans le module Odoo `stock_demand_forecast`.

| Élément | Rôle | Fichiers |
|---|---|---|
| Données | demande par jour, stock, commandes en cours, délais, coûts | `models/product_replenishment_data.py` |
| Jeu de données | découpage des périodes, prévisions sans regarder le futur | `tools/replenishment_dataset.py` |
| Simulateur | environnement Gymnasium, sans dépendance à Odoo | `rl/environment.py` |
| Agents | DQN et PPO, avec Stable-Baselines3 et PyTorch | `rl/training.py` |
| Politiques statiques et évaluation | (s, Q), (s, S), réglage, comparaison | `rl/policies.py`, `rl/evaluation.py` |
| Décisions et commandes | travail quotidien, demandes de prix, confirmation | `models/replenishment_decision.py` |
| Écrans | agents, décisions, comparaison | `views/`, `static/src/` |

Les entraînements, les évaluations et les décisions s'exécutent dans un processus séparé : Odoo reste disponible pendant ce temps.

### De la décision à la commande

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

## 3. L'environnement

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

## 4. Les agents

| | DQN | PPO |
|---|---|---|
| Principe | apprend la valeur de chaque action | apprend directement la politique |
| Durée d'entraînement | 120 000 jours simulés | 200 000 jours simulés |
| Réseau | 2 couches de 64 neurones | 2 couches de 64 neurones |

Un agent est entraîné pour chaque produit. Les réglages ont été choisis sur la période de validation, dans la partie 2 du projet,
et n'ont plus changé depuis.

## 5. Méthode d'évaluation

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

## 6. Résultats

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

### 6.4 Démonstration dans Odoo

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

1. **Le Min-Max comparé ne s'adapte pas.** C'est la politique statique demandée, mais Odoo permet de recalculer ses niveaux. Un Min-Max réglé de
   nouveau chaque mois aurait sans doute réduit une partie des ruptures du tube et du coussin. C'est la première comparaison à ajouter, sur de
   nouvelles données : la période de test a maintenant été vue.
2. **Une seule histoire de demande.** Les 300 simulations ne font varier que les délais. Les intervalles ne disent rien d'une autre demande.
3. **Peu de délais observés** : 13 ou 14 réceptions par fournisseur pendant la période de test, retirées au hasard 300 fois. Les produits d'un même fournisseur
   partagent ces délais.
4. **Données de démonstration.** Les ventes, les livraisons et le changement d'octobre sont générés, pas observés.
5. **Coûts uniformes.** La même pénalité de 5,00 pour une vis et pour un panneau n'est pas réaliste et pèse beaucoup dans les totaux.
6. **Angles morts.** L'agent PPO de la serrure, et celui des vis dans certaines situations, ne commandent rien même avec un stock vide. Dans Odoo, le
   Min-Max réglé les remplace ; dans l'évaluation, ils jouent seuls (2 % et 7 % des jours).
7. **Beaucoup de comparaisons.** Avec un intervalle à 95 % et 10 produits, un verdict isolé peut être dû au hasard.
8. **Un agent par produit**, sans remise sur quantité, ni commande groupée, ni limite de budget ou d'entrepôt. Le stock lu ne déduit pas les réservations.

## 8. Conclusion

La chaîne complète fonctionne : l'état d'Odoo, la décision d'un agent, la demande de prix, puis le bon de commande, avec des protections
contre les doublons, les montants trop élevés et les erreurs.

L'apprentissage par renforcement n'est pas meilleur partout. Nous recommanderions un agent, plutôt DQN, pour les produits dont la demande évolue ou dont
le fournisseur est irrégulier, et un Min-Max réglé avec les vrais délais pour les autres. Le gain le plus simple à obtenir ne demande d'ailleurs aucun agent :
passer du Min-Max usuel, fondé sur le délai promis, à un Min-Max réglé avec les délais observés et les coûts fait passer le total de 652 à
35 par jour. Les vis représentent à elles seules 558 de ces 652.
