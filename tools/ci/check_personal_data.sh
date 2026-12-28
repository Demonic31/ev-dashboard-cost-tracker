#!/usr/bin/env bash
# Cherche des données personnelles (domaine, identifiants, adresses IP…) dans les fichiers suivis et leurs noms.
# PERSONAL_PATTERNS : une expression régulière étendue par ligne, sans tenir compte de la casse (secret GitHub).
# Les journaux de la CI sont publics : n'affiche que le numéro du motif et les fichiers, jamais le motif ni le texte.
set -euo pipefail
cd "$(dirname "$0")/../.."

if [[ -z ${PERSONAL_PATTERNS//[[:space:]]/} ]]; then
  # Cas normal pour un fork ou Dependabot : GitHub ne leur transmet pas les secrets
  echo "::warning::PERSONAL_PATTERNS absent : données personnelles non vérifiées"
  exit 0
fi

number=0
found=0
while IFS= read -r pattern; do
  pattern=${pattern%$'\r'}
  [[ -z ${pattern//[[:space:]]/} ]] && continue
  number=$((number + 1))
  status=0
  # -a : fouille aussi les fichiers binaires
  files=$(git grep -laiE -e "$pattern" 2>/dev/null) || status=$?
  if ((status > 1)); then
    echo "Motif n° $number : expression régulière invalide" >&2
    exit 2
  fi
  names=$(git ls-files | grep -ciE -e "$pattern") || true
  if [[ -n $files ]]; then
    found=1
    echo "Motif n° $number trouvé dans :" >&2
    # Un nom de fichier peut lui-même contenir le motif
    grep -viE -e "$pattern" <<< "$files" | sed 's/^/  - /' >&2 || true
  fi
  if ((names > 0)); then
    found=1
    echo "Motif n° $number trouvé dans $names nom(s) de fichier" >&2
  fi
done <<< "$PERSONAL_PATTERNS"

((found == 0)) || exit 1
echo "Aucune donnée personnelle ($number motif(s) vérifié(s))"
