#!/bin/sh
# Runs once, when the data volume is empty. The API reads the warehouse through this role and nothing else:
# no writes, no other schema, no temp tables, a deadline on every statement.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v reader_password="$WAREHOUSE_READER_PASSWORD" <<'SQL'
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE TEMPORARY ON DATABASE :"DBNAME" FROM PUBLIC;
CREATE ROLE metricpilot_ro LOGIN PASSWORD :'reader_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 40;
GRANT CONNECT ON DATABASE :"DBNAME" TO metricpilot_ro;
ALTER ROLE metricpilot_ro SET default_transaction_read_only = on;
ALTER ROLE metricpilot_ro SET statement_timeout = '30s';
ALTER ROLE metricpilot_ro SET search_path = warehouse;
SQL
