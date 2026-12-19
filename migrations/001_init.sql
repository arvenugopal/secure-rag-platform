-- Secure RAG platform schema. Run by the migration role (table owner), never by the app role.
-- Tenant isolation and document access are enforced by row-level security, so a bug in the
-- application's SQL cannot return another tenant's rows or chunks above the caller's clearance.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_app') THEN
    CREATE ROLE rag_app NOLOGIN NOBYPASSRLS;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version text PRIMARY KEY,
  applied_at timestamptz NOT NULL DEFAULT now()
);

-- Session context helpers. Values are set per transaction with set_config(..., true).
CREATE OR REPLACE FUNCTION app_tenant() RETURNS uuid LANGUAGE sql STABLE AS
$$ SELECT nullif(current_setting('app.tenant_id', true), '')::uuid $$;
CREATE OR REPLACE FUNCTION app_clearance() RETURNS smallint LANGUAGE sql STABLE AS
$$ SELECT coalesce(nullif(current_setting('app.clearance', true), '')::smallint, -1) $$;
CREATE OR REPLACE FUNCTION app_groups() RETURNS text[] LANGUAGE sql STABLE AS
$$ SELECT coalesce(string_to_array(nullif(current_setting('app.groups', true), ''), ','), '{}') $$;
CREATE OR REPLACE FUNCTION app_is_admin() RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT coalesce(current_setting('app.is_admin', true), '') = 'on' $$;
CREATE OR REPLACE FUNCTION app_can_read(label smallint, groups text[]) RETURNS boolean
LANGUAGE sql STABLE AS
$$ SELECT label <= app_clearance() AND (cardinality(groups) = 0 OR groups && app_groups()) $$;

CREATE TABLE IF NOT EXISTS tenants (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  data_region text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS api_keys (
  key_id text PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  secret_hash text NOT NULL,
  subject text NOT NULL,
  roles text[] NOT NULL,
  groups text[] NOT NULL DEFAULT '{}',
  clearance smallint NOT NULL CHECK (clearance BETWEEN 0 AND 3),
  revoked boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS documents (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  title text NOT NULL,
  media_type text NOT NULL,
  content_sha256 char(64) NOT NULL,
  classification smallint NOT NULL CHECK (classification BETWEEN 0 AND 3),
  allowed_groups text[] NOT NULL DEFAULT '{}',
  uploaded_by text NOT NULL,
  status text NOT NULL,
  error text,
  chunk_count integer NOT NULL DEFAULT 0,
  pii_redactions integer NOT NULL DEFAULT 0,
  quarantined_chunks integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, content_sha256)
);

CREATE TABLE IF NOT EXISTS chunks (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  document_title text NOT NULL,
  ordinal integer NOT NULL,
  page integer,
  body text NOT NULL,
  body_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', body)) STORED,
  embedding vector(1024) NOT NULL,
  classification smallint NOT NULL,
  allowed_groups text[] NOT NULL DEFAULT '{}',
  quarantined boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv_gin ON chunks USING gin (body_tsv);
CREATE INDEX IF NOT EXISTS chunks_tenant_doc ON chunks (tenant_id, document_id);

CREATE TABLE IF NOT EXISTS audit_events (
  id bigserial PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  actor text NOT NULL,
  action text NOT NULL,
  target text NOT NULL,
  outcome text NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}',
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_tenant_at ON audit_events (tenant_id, at DESC);

CREATE TABLE IF NOT EXISTS model_usage (
  id bigserial PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  model text NOT NULL,
  input_tokens integer NOT NULL,
  output_tokens integer NOT NULL,
  cost_usd numeric(12, 6) NOT NULL,
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS usage_tenant_at ON model_usage (tenant_id, at);

-- Row-level security. FORCE makes it apply even to the table owner outside the migrator.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
-- api_keys is ENABLE but not FORCE: the owner-run definer function below must read it by key id.
ALTER TABLE api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_events FORCE ROW LEVEL SECURITY;
ALTER TABLE model_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_usage FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_self ON tenants;
CREATE POLICY tenant_self ON tenants USING (id = app_tenant()) WITH CHECK (id = app_tenant());

DROP POLICY IF EXISTS tenant_keys ON api_keys;
CREATE POLICY tenant_keys ON api_keys USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

-- Documents: metadata visible to readers who could read the content, and to tenant admins.
DROP POLICY IF EXISTS doc_select ON documents;
CREATE POLICY doc_select ON documents FOR SELECT
  USING (tenant_id = app_tenant() AND (app_is_admin() OR app_can_read(classification, allowed_groups)));
DROP POLICY IF EXISTS doc_insert ON documents;
CREATE POLICY doc_insert ON documents FOR INSERT WITH CHECK (tenant_id = app_tenant());
DROP POLICY IF EXISTS doc_update ON documents;
CREATE POLICY doc_update ON documents FOR UPDATE
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
DROP POLICY IF EXISTS doc_delete ON documents;
CREATE POLICY doc_delete ON documents FOR DELETE USING (tenant_id = app_tenant());

-- Chunks: content is readable only within clearance and group lists. No admin bypass.
DROP POLICY IF EXISTS chunk_select ON chunks;
CREATE POLICY chunk_select ON chunks FOR SELECT
  USING (tenant_id = app_tenant() AND app_can_read(classification, allowed_groups));
DROP POLICY IF EXISTS chunk_insert ON chunks;
CREATE POLICY chunk_insert ON chunks FOR INSERT WITH CHECK (tenant_id = app_tenant());
DROP POLICY IF EXISTS chunk_delete ON chunks;
CREATE POLICY chunk_delete ON chunks FOR DELETE USING (tenant_id = app_tenant());

DROP POLICY IF EXISTS tenant_audit ON audit_events;
CREATE POLICY tenant_audit ON audit_events USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
DROP POLICY IF EXISTS tenant_usage ON model_usage;
CREATE POLICY tenant_usage ON model_usage USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

-- API key lookup happens before the tenant is known. This narrow definer function returns one
-- key row by id, so the app role never needs cross-tenant read access to api_keys.
CREATE OR REPLACE FUNCTION auth_lookup_api_key(p_key_id text)
RETURNS TABLE (key_id text, tenant_id uuid, secret_hash text, subject text, roles text[],
               groups text[], clearance smallint, revoked boolean, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS
$$ SELECT k.key_id, k.tenant_id, k.secret_hash, k.subject, k.roles, k.groups, k.clearance,
          k.revoked, k.created_at
     FROM api_keys k WHERE k.key_id = p_key_id $$;
REVOKE ALL ON FUNCTION auth_lookup_api_key(text) FROM PUBLIC;

-- Grant only what the app needs. No TRUNCATE, no DDL.
GRANT USAGE ON SCHEMA public TO rag_app;
GRANT SELECT, INSERT ON tenants TO rag_app;
GRANT SELECT, INSERT, UPDATE ON api_keys TO rag_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON documents, chunks TO rag_app;
GRANT SELECT, INSERT ON audit_events, model_usage TO rag_app;
GRANT USAGE ON SEQUENCE audit_events_id_seq, model_usage_id_seq TO rag_app;
GRANT EXECUTE ON FUNCTION auth_lookup_api_key(text), app_tenant(), app_clearance(), app_groups(),
  app_is_admin(), app_can_read(smallint, text[]) TO rag_app;

INSERT INTO schema_migrations (version) VALUES ('001_init') ON CONFLICT DO NOTHING;
