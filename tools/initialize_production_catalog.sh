#!/bin/sh
# Create an organizer-backed deployment database and private import audit once.
set -eu
umask 077
[ "$#" -eq 4 ] || { echo 'Usage: sh tools/initialize_production_catalog.sh PYTHON ARCHIVE DATABASE AUDIT' >&2; exit 2; }
python=$1
archive=$2
database=$3
audit=$4
[ -x "$python" ] && [ -f "$archive" ] && [ ! -L "$archive" ] || exit 2
case "$database" in /*) ;; *) echo 'Database path must be absolute.' >&2; exit 2;; esac
case "$audit" in /*) ;; *) echo 'Audit path must be absolute.' >&2; exit 2;; esac
[ ! -e "$database" ] && [ ! -e "$audit" ] || { echo 'Database and audit must be new paths.' >&2; exit 2; }
"$python" -m tools.import_organizer "$archive" --database "$database" --output "$audit" --availability listed
TWIGGY_DEV_DB="$database" TWIGGY_CATALOG_SOURCE=organizer-v1 "$python" -m tools.migrate
