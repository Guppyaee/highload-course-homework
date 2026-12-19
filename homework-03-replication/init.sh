#!/bin/sh
echo 'host replication postgres all scram-sha-256' >> "$PGDATA/pg_hba.conf"
psql -v ON_ERROR_STOP=1 -U postgres -d social <<'SQL'
CREATE EXTENSION pg_stat_statements;
CREATE INDEX users_search_prefix_idx ON users (last_name, first_name);
CREATE TABLE write_probe (run text, id bigint, PRIMARY KEY (run, id));
SQL
