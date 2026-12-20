# Rapport Mizan : sources LaTeX

Le PDF final est `main.pdf`.

## Compiler

Il faut une distribution LaTeX (MiKTeX ou TeX Live) avec `pdflatex` et `biber`. Depuis ce dossier :

```
pdflatex main
biber main
pdflatex main
pdflatex main
```

ou, si Perl est installé : `latexmk -pdf main.tex`. La première compilation avec MiKTeX peut télécharger des paquets.

## Contenu

| Élément | Contenu |
|---|---|
| `main.tex` | document principal |
| `preambule.tex` | paquets, couleurs, styles des figures, du code et des tableaux |
| `preliminaires/` | page de garde, remerciements, résumé et abstract, listes |
| `chapitres/` | introduction, huit chapitres, conclusion |
| `annexes/` | installation, dictionnaire de données, paramètres |
| `images/` | logo de l'école et captures d'écran (`captures/`) |
| `donnees/` | courbes d'apprentissage lues par les graphiques |
| `bibliographie.bib` | références |

Les schémas et les graphiques sont dessinés en TikZ et pgfplots dans les chapitres : ils se modifient dans le texte source.
