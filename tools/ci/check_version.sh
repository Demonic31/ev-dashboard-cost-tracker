#!/usr/bin/env bash
# web/VERSION doit être la première version de CHANGELOG.md, au format « ## <version> — <AAAA-MM-JJ> ».
set -euo pipefail
cd "$(dirname "$0")/../.."

version=$(tr -d '[:space:]' < web/VERSION)
title=$(grep -m1 '^## ' CHANGELOG.md || true)
if [[ ! $title =~ ^##\ ([0-9]+\.[0-9]+\.[0-9]+)\ —\ [0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
  echo "CHANGELOG.md : premier titre invalide : « $title »" >&2
  exit 1
fi
if [[ ${BASH_REMATCH[1]} != "$version" ]]; then
  echo "web/VERSION ($version) différent de la première version de CHANGELOG.md (${BASH_REMATCH[1]})" >&2
  exit 1
fi
echo "Version $version : web/VERSION et CHANGELOG.md concordent"
