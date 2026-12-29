# The roles, schemas and grants from docs/guides/database.md, with the example tables.
set -eu
run() { psql -v ON_ERROR_STOP=1 -U postgres -d statsforge "$@"; }
run <<SQL
CREATE ROLE statsforge_hub LOGIN PASSWORD '$(cat /passwords/hub)';
CREATE ROLE statsforge_read LOGIN PASSWORD '$(cat /passwords/read)';
CREATE ROLE statsforge_write LOGIN PASSWORD '$(cat /passwords/write)';
CREATE SCHEMA statsforge;
GRANT USAGE, CREATE ON SCHEMA statsforge TO statsforge_hub;
SQL
for schema in fraud credit; do
    run -c "CREATE SCHEMA $schema"
    run -f "/tables/$schema.sql"
    run <<SQL
GRANT USAGE ON SCHEMA $schema TO statsforge_read;
GRANT USAGE, CREATE ON SCHEMA $schema TO statsforge_write;
GRANT SELECT ON ALL TABLES IN SCHEMA $schema TO statsforge_read;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA $schema TO statsforge_write;
ALTER DEFAULT PRIVILEGES FOR ROLE statsforge_write IN SCHEMA $schema GRANT SELECT ON TABLES TO statsforge_read;
SQL
done
