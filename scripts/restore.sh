#! /bin/bash
# Restore the library from a folder that scripts/backup.sh wrote.
# The current database moves to replaced/ beside it. A snapshot that is not complete changes nothing.
set -euo pipefail

docker=
if [ "${1-}" = --docker ]; then docker=yes; shift; fi
if [ $# -ne 1 ] || [[ $1 == "" || $1 == -* ]]; then
  echo "Usage: scripts/restore.sh [--docker] FOLDER" >&2
  exit 2
fi
# The container has another user, who may lack the permission to read the backup, so this shell opens the file.
exec 3< "$1/memes.db"
# The settings of the app and Docker Compose depend on the current folder. An inherited CDPATH could lead to another
# checkout, and to its library.
CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# Docker can lose the end of the input without an error. SQLite refuses a file that lacks a whole page, and an empty
# file has no table, but SQLite accepts a cut in the last page.
check='import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("SELECT id FROM memes")
[page_size] = db.execute("PRAGMA page_size").fetchone()
if os.path.getsize(sys.argv[1]) % page_size:
    sys.exit("The snapshot is cut.")'

# The arguments are the path of the database and the check. The snapshot is the standard input. Only the owner may read
# the new files, because the backup can be private.
# The -wal and -shm files move too, because SQLite could otherwise apply old changes to the restored database.
steps='
  umask 077
  db=$1
  folder=$(dirname "$db")
  temporary=$(mktemp -d "$folder/restore.XXXXXX")
  clean_up() { rm -r "$temporary"; }
  trap clean_up EXIT
  cat > "$temporary/memes.db"
  python -c "$2" "$temporary/memes.db"
  mkdir "$folder/replaced"
  for file in "$db" "$db-wal" "$db-shm"; do
    if [ -e "$file" ]; then mv "$file" "$folder/replaced/"; fi
  done
  mv "$temporary/memes.db" "$db"
'

if [ "$docker" ]; then
  docker compose stop backend worker
  docker compose run --rm --no-deps -T backend sh -ec "$steps" restore /data/memes.db "$check" <&3
  docker compose up -d
else
  db=$(uv run python -c 'from backend.app.config import get_settings; print(get_settings().db_path)')
  uv run sh -ec "$steps" restore "$db" "$check" <&3
fi
echo "The library is restored. The previous database, if there was one, is in the folder replaced/ beside it."
