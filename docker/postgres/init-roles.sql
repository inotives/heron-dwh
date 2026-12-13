-- First-boot schemas, schema grants, and default privileges (spec 5.1, D17, D19).
--
-- This file holds no credentials (D15). Roles and passwords come only from
-- bootstrap-roles.sh, which must run first. 00-init.sh runs both, in order,
-- with ON_ERROR_STOP=1, in the POSTGRES_DB database, as the superuser.
--
-- This file runs only when the data volume is first created (D19). After that:
--   - change grants on migrator-owned objects in Alembic migrations;
--   - change grants on dbt models through dbt `grants` config;
--   - change roles or role attributes through bootstrap-roles.sh.
-- Never rely on editing this file alone. Every statement is safe to re-run.
--
-- Privilege matrix:
--   migrator         owns auth, config, audit, raw
--   app_writer       SELECT/INSERT/UPDATE/DELETE on auth, config, audit
--   ingest_writer    INSERT/SELECT on raw, SELECT on config
--   dbt_transformer  SELECT on raw and config; owns staging, intermediate, mart
--   mcp_reader       SELECT on mart only

-- Nobody but the owner creates objects in public.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Schemas and owners.
CREATE SCHEMA IF NOT EXISTS auth AUTHORIZATION migrator;
CREATE SCHEMA IF NOT EXISTS config AUTHORIZATION migrator;
CREATE SCHEMA IF NOT EXISTS audit AUTHORIZATION migrator;
CREATE SCHEMA IF NOT EXISTS raw AUTHORIZATION migrator;
CREATE SCHEMA IF NOT EXISTS staging AUTHORIZATION dbt_transformer;
CREATE SCHEMA IF NOT EXISTS intermediate AUTHORIZATION dbt_transformer;
CREATE SCHEMA IF NOT EXISTS mart AUTHORIZATION dbt_transformer;

-- Enforce owners if a schema already existed.
ALTER SCHEMA auth OWNER TO migrator;
ALTER SCHEMA config OWNER TO migrator;
ALTER SCHEMA audit OWNER TO migrator;
ALTER SCHEMA raw OWNER TO migrator;
ALTER SCHEMA staging OWNER TO dbt_transformer;
ALTER SCHEMA intermediate OWNER TO dbt_transformer;
ALTER SCHEMA mart OWNER TO dbt_transformer;

-- Schema USAGE.
GRANT USAGE ON SCHEMA auth, config, audit TO app_writer;
GRANT USAGE ON SCHEMA raw, config TO ingest_writer;
GRANT USAGE ON SCHEMA raw, config TO dbt_transformer;
GRANT USAGE ON SCHEMA mart TO mcp_reader;

-- Default privileges for objects migrator creates later (Alembic).
-- app_writer: read/write on auth, config, audit.
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA auth, config, audit
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA auth, config, audit
    GRANT USAGE, SELECT ON SEQUENCES TO app_writer;

-- ingest_writer: INSERT/SELECT on raw, SELECT on config.
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA raw
    GRANT INSERT, SELECT ON TABLES TO ingest_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA raw
    GRANT USAGE ON SEQUENCES TO ingest_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA config
    GRANT SELECT ON TABLES TO ingest_writer;

-- dbt_transformer: SELECT on raw and config.
ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA raw, config
    GRANT SELECT ON TABLES TO dbt_transformer;

-- Default privileges for objects dbt_transformer creates later (dbt).
-- mcp_reader: SELECT on mart only.
ALTER DEFAULT PRIVILEGES FOR ROLE dbt_transformer IN SCHEMA mart
    GRANT SELECT ON TABLES TO mcp_reader;
