CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS source_registry (
    resource_id TEXT PRIMARY KEY,
    resource_name TEXT NOT NULL,
    domain_code TEXT,
    module_code TEXT,
    source_url TEXT,
    license TEXT,
    connector_status TEXT DEFAULT 'not_evaluated',
    verified_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS documents (
    document_id BIGSERIAL PRIMARY KEY,
    source_resource_id TEXT REFERENCES source_registry(resource_id),
    title TEXT,
    body TEXT,
    language TEXT,
    published_at TIMESTAMPTZ,
    retrieved_at TIMESTAMPTZ DEFAULT now(),
    source_url TEXT,
    content_hash TEXT UNIQUE,
    metadata JSONB DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS observations (
    observation_id BIGSERIAL PRIMARY KEY,
    source_resource_id TEXT REFERENCES source_registry(resource_id),
    subject_id TEXT,
    indicator_code TEXT,
    numeric_value DOUBLE PRECISION,
    unit TEXT,
    observed_at DATE,
    geography_code TEXT,
    geometry GEOMETRY(Geometry, 4326),
    source_url TEXT,
    retrieved_at TIMESTAMPTZ DEFAULT now(),
    metadata JSONB DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_documents_source
    ON documents(source_resource_id);

CREATE INDEX IF NOT EXISTS idx_observations_geo
    ON observations USING GIST(geometry);

CREATE INDEX IF NOT EXISTS idx_observations_subject_time
    ON observations(subject_id, observed_at);

CREATE INDEX IF NOT EXISTS idx_documents_metadata
    ON documents USING GIN(metadata);