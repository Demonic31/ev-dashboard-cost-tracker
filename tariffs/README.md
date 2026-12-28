# Offres d'électricité du comparatif

Chaque fournisseur a son dossier : `tariffs/<fournisseur>/offers.json`. Le fichier décrit les **règles** de ses offres ; les **prix** viennent des tarifs officiels ([`web/tariffs.py`](../web/tariffs.py)) ou de `.env`. Le calcul est le même pour toutes les offres ([`web/static/offers.js`](../web/static/offers.js)) : une recharge est découpée par pas de 5 minutes, et chaque pas prend le prix de la **première règle qui lui correspond**.

## Exemple

```json
{
  "provider": "EDF",
  "offers": [
    {
      "id": "nuit-et-week-end",
      "name": "Nuit et week-end",
      "color": "--base",
      "prices": { "bas": { "env": "NUIT_LOW_PRICE_KWH" }, "haut": { "env": "NUIT_HIGH_PRICE_KWH" } },
      "hours": { "nuit": [[23, 7]] },
      "rules": [
        { "days": ["weekend", "holiday"], "price": "bas", "part": "au prix bas" },
        { "hours": "nuit", "price": "bas", "part": "au prix bas" },
        { "price": "haut", "part": "au prix haut" }
      ],
      "detail": ["HP {price.haut} · nuit {hours.nuit} et week-end {price.bas} €/kWh", "{split}"]
    }
  ]
}
```

## Champs d'une offre

| Champ | Rôle |
| :--- | :--- |
| `id` | Identifiant unique, utilisé par `OFFERS` dans `.env` |
| `name`, `color` | Nom affiché et couleur de la barre (variable CSS du dashboard) |
| `prices` | Prix TTC du kWh, par tranche. `env` : variable du `.env`, prioritaire et sans date. `source` : tarif officiel relu chaque jour, `<source>.<tranche>` (voir plus bas). `history` : prix datés écrits à la main, `[{"since": "2026-08-01", "price": 0.2}]`. Chaque recharge prend le prix en vigueur le jour où elle commence |
| `hours` | Plages horaires nommées, en heures ; `[23, 7]` passe minuit. Le nom `meter` est réservé aux heures creuses du compteur (onglet `Paramètres` du Sheet) |
| `rules` | Règles, dans l'ordre. La dernière est sans condition |
| `detail` | Lignes de l'info-bulle : `{price.x}`, `{hours.x}`, `{split}` (répartition de la période), `{calendar}` |
| `parts` | Facultatif : ordre des parts dans `{split}` |
| `method` | Facultatif : texte ajouté à « Méthode de calcul » |
| `calendar` | Facultatif : jours particuliers lus par le serveur (voir Zen Flex et Heures Eco+) |
| `subscription` | Facultatif : abonnement mensuel par puissance, ex. `{"6": 15.5}`. Pas encore utilisé dans le calcul |
| `cost` | `"sheet"` : coût calculé par le Sheet. Réservé à l'offre de référence (Tempo), une seule en tout |

## Conditions d'une règle

Toutes les conditions présentes doivent être remplies.

| Condition | Valeur |
| :--- | :--- |
| `hours` | Nom d'une plage, ou `meter` |
| `days` | `weekend`, `holiday` (l'un ou l'autre) |
| `months` | Premier et dernier mois inclus ; `[11, 3]` passe la fin d'année |
| `calendar` | `true` : jour particulier du calendrier de l'offre |

`price` donne la tranche appliquée ; `part`, facultatif, le libellé de la part dans `{split}`.

Une recharge sans heure de fin utilise le jour où elle commence et sa répartition HC/HP Tempo.

## Sources de tarifs

La ligne de la grille est choisie par `SUBSCRIBED_KVA`.

| Source | Tranches | Origine |
| :--- | :--- | :--- |
| `cre_base` | `all` | CSV de la CRE |
| `cre_hphc` | `hc`, `hp` | CSV de la CRE |
| `cre_tempo` | `bleu_hc`, `bleu_hp`, `blanc_hc`… | CSV de la CRE (sert à vérifier la grille du Sheet) |
| `edf_zen_hc` | `low`, `high` | Grille PDF d'EDF |
| `edf_zen_flex` | `eco_hc`, `eco_hp`, `sob_hc`, `sob_hp` | Grille PDF d'EDF |
| `te_charge_heures` | `hsc`, `hc`, `hp` | Grille PDF de TotalEnergies |
| `te_heures_eco_plus` | `hc`, `hp`, `vigilance` | Grille PDF de TotalEnergies |
| `gdb_novafixe` | `hc`, `hp` | Relevés du comparateur energie-info.fr, republiés par Boncourant (la date est celle du premier relevé à ce prix) |

Calendriers (`calendar.source`) : `zen_flex` (type `sobriete`, API du site EDF) et `te_eclair` (type `eclair`, page « historique » de TotalEnergies) et `tempo` (type `BLEU`, `BLANC` ou `ROUGE`, couleurs du Sheet).

Les prix d'Octopus Energy sont écrits à la main (`history`) : à chaque nouvelle grille, ajouter une ligne `{ "since", "price" }` par tranche dans `octopus/offers.json`, sans effacer les anciennes.

## Ajouter une offre

1. La décrire dans le fichier de son fournisseur.
2. Sans `source`, ajouter ses variables de prix à `.env`, `.env.example` et au service `ev-dashboard` de `docker-compose.yml`.
3. Relancer `docker compose up -d --build ev-dashboard`. Une description invalide arrête le démarrage, avec la cause dans les logs.
