#!/bin/sh
set -eu
if [ ! -s "$PGDATA/PG_VERSION" ]; then
    chown postgres:postgres "$PGDATA"
    chmod 700 "$PGDATA"
    su-exec postgres pg_basebackup -D "$PGDATA" -X stream -R -c fast \
        -d "host=primary user=postgres password=$POSTGRES_PASSWORD application_name=$HOSTNAME"
fi
exec docker-entrypoint.sh "$@"
