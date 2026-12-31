#! /bin/bash
# Back up the whole library to a new folder, while the app keeps running.
# README.md describes the parts of the folder. A folder without metadata.json is incomplete.
set -euo pipefail

docker=
if [ "${1-}" = --docker ]; then docker=yes; shift; fi
if [ $# -ne 1 ] || [[ $1 == "" || $1 == -* ]]; then
  echo "Usage: scripts/backup.sh [--docker] FOLDER" >&2
  exit 2
fi
folder=$1
if [[ $folder != /* ]]; then folder=$PWD/$folder; fi
# The settings of the app and Docker Compose depend on the current folder. An inherited CDPATH could lead to another
# checkout, and to its library.
CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

if [ ! "$docker" ]; then
  exec uv run python -m backend.app.export "$folder"
fi

mkdir -- "$folder"
# The metadata comes last in the stream, so no cut stream can hold it without the other parts.
docker compose exec -T backend sh -ec '
  temporary=$(mktemp -d)
  trap "rm -r $temporary" EXIT
  python -m backend.app.export "$temporary/export" >&2
  cd "$temporary/export"
  mv metadata.json metadata.json.partial
  tar -cf - images memes.db metadata.json.partial
' | tar -C "$folder" -xf -
# This name marks the backup as complete, so the file gets it only after the whole transfer.
mv -- "$folder/metadata.json.partial" "$folder/metadata.json"
echo "The backup in $folder is complete."
