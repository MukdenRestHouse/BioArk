-- Canonical schema for registry.db, exported from sqlite_master (2026-12-24).

-- Apply with: python -m resource_registry.db --apply-schema  (or scripts.import_excel).

-- FTS5 shadow tables are created by the virtual table itself and are not listed here.



CREATE TABLE IF NOT EXISTS acquisition_attempts (
    capability_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (capability_id, source_url)
);

CREATE TABLE IF NOT EXISTS binding_capabilities (
    binding_id TEXT NOT NULL REFERENCES invocation_bindings(binding_id) ON DELETE CASCADE,
    capability_id TEXT NOT NULL,
    PRIMARY KEY (binding_id, capability_id)
);

CREATE TABLE IF NOT EXISTS capability_domains (
                capability_id TEXT PRIMARY KEY,
                capability_name TEXT NOT NULL,
                boundary TEXT NOT NULL DEFAULT '',
                agent_roles TEXT NOT NULL DEFAULT '',
                scope TEXT NOT NULL DEFAULT ''
            );

CREATE TABLE IF NOT EXISTS cockpit_candidate_checks (
    indicator_id TEXT PRIMARY KEY,
    checked_at TEXT NOT NULL,
    countries INTEGER NOT NULL DEFAULT 0,
    latest_year INTEGER,
    verdict TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cockpit_indicators (
    indicator_id TEXT NOT NULL,
    layer TEXT NOT NULL,
    title TEXT NOT NULL,
    short_title TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT '',
    title_en TEXT NOT NULL DEFAULT '',
    added_by TEXT NOT NULL,
    added_at TEXT NOT NULL,
    countries INTEGER,
    latest_year INTEGER,
    PRIMARY KEY (indicator_id, layer)
);

CREATE TABLE IF NOT EXISTS connector_proposals (
    proposal_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES resource_candidates(candidate_id),
    connector_name TEXT NOT NULL,
    strategy TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'review_required',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execution_events (
                event_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES execution_tasks(task_id),
                step_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                server_id TEXT NOT NULL,
                server_name TEXT NOT NULL,
                server_version TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                duration_ms INTEGER,
                input_summary TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                output_summary TEXT NOT NULL DEFAULT '',
                error_summary TEXT NOT NULL DEFAULT '',
                permission_info TEXT NOT NULL,
                evidence_ids_json TEXT NOT NULL DEFAULT '[]',
                UNIQUE(task_id, step_id)
            );

CREATE TABLE IF NOT EXISTS execution_evidence (
                evidence_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES execution_tasks(task_id),
                source_url TEXT NOT NULL,
                source_host TEXT NOT NULL,
                source_tool TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                UNIQUE(task_id, source_url)
            );

CREATE TABLE IF NOT EXISTS execution_model_events (
                event_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES execution_tasks(task_id),
                step_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                prompt_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                duration_ms INTEGER NOT NULL,
                prompt_tokens INTEGER,
                completion_tokens INTEGER,
                error_type TEXT NOT NULL DEFAULT '',
                UNIQUE(task_id, step_id)
            );

CREATE TABLE IF NOT EXISTS execution_tasks (
                task_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                task_summary TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT
            );

CREATE TABLE IF NOT EXISTS invocation_bindings (
    binding_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    purpose TEXT NOT NULL,
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    spec_json TEXT NOT NULL,
    inputs_json TEXT NOT NULL DEFAULT '[]',
    origin TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    verified_at TEXT,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    last_used_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    properties_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(entity_type, canonical_name)
);

CREATE TABLE IF NOT EXISTS knowledge_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    properties_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(event_type, summary, occurred_at)
);

CREATE TABLE IF NOT EXISTS knowledge_relations (
    relation_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES knowledge_entities(entity_id),
    predicate TEXT NOT NULL,
    object_id TEXT NOT NULL REFERENCES knowledge_entities(entity_id),
    properties_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(subject_id, predicate, object_id)
);

CREATE TABLE IF NOT EXISTS mcp_registry_entries (
    registry_entry_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL UNIQUE REFERENCES connector_proposals(proposal_id),
    server_id TEXT NOT NULL UNIQUE,
    manifest_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'staged_for_review',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_invocation_log (
    invocation_id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL,
    succeeded INTEGER NOT NULL,
    outcome_code TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_registry (
    model_id TEXT PRIMARY KEY,
    official_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    source_url TEXT NOT NULL,
    catalog_source TEXT NOT NULL,
    model_type TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    pricing_status TEXT NOT NULL DEFAULT 'unknown',
    service_status TEXT NOT NULL DEFAULT 'unknown',
    verification_status TEXT NOT NULL DEFAULT 'candidate_unverified',
    confidence REAL NOT NULL DEFAULT 0,
    last_verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ontology_codes (
    scheme TEXT NOT NULL,
    code TEXT NOT NULL,
    entity_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    PRIMARY KEY (scheme, code)
);

CREATE TABLE IF NOT EXISTS ontology_schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ontology_seed_state (
    name TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    stats_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS ontology_update_runs (
    run_id TEXT PRIMARY KEY,
    trigger_source TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    stats_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS ontology_watch_state (
    capability_id TEXT NOT NULL,
    query TEXT NOT NULL,
    last_run_at TEXT,
    last_seen INTEGER NOT NULL DEFAULT 0,
    last_new INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (capability_id, query)
);

CREATE TABLE IF NOT EXISTS open_resource_registry (
    resource_id TEXT PRIMARY KEY REFERENCES resource_ontology_entities(entity_id),
    provider TEXT NOT NULL DEFAULT 'unknown',
    official_url TEXT NOT NULL DEFAULT '',
    github_url TEXT NOT NULL DEFAULT '',
    domains_json TEXT NOT NULL DEFAULT '[]',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    input_schema_json TEXT NOT NULL DEFAULT '{}',
    output_schema_json TEXT NOT NULL DEFAULT '{}',
    access_method TEXT NOT NULL DEFAULT '',
    authentication TEXT NOT NULL DEFAULT 'unknown',
    pricing_model TEXT NOT NULL DEFAULT 'unknown',
    free_tier TEXT NOT NULL DEFAULT 'unknown',
    license TEXT NOT NULL DEFAULT 'unknown',
    dependencies_json TEXT NOT NULL DEFAULT '[]',
    installation_method TEXT NOT NULL DEFAULT '',
    api_documentation TEXT NOT NULL DEFAULT '',
    mcp_available INTEGER NOT NULL DEFAULT 0,
    mcp_required INTEGER NOT NULL DEFAULT 0,
    execution_method TEXT NOT NULL DEFAULT '',
    maintenance_status TEXT NOT NULL DEFAULT 'unknown',
    last_verified_at TEXT,
    verification_evidence_json TEXT NOT NULL DEFAULT '[]',
    security_risk TEXT NOT NULL DEFAULT 'unknown',
    confidence REAL NOT NULL DEFAULT 0,
    validation_status TEXT NOT NULL DEFAULT 'candidate_unverified',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS planned_mcp_servers (
                mcp_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                responsibility TEXT NOT NULL DEFAULT '',
                capability_ids TEXT NOT NULL DEFAULT '',
                source_types TEXT NOT NULL DEFAULT '',
                adapter_family TEXT NOT NULL DEFAULT '',
                suggested_tools TEXT NOT NULL DEFAULT '',
                governance TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT ''
            );

CREATE TABLE IF NOT EXISTS resource_agent_runs (
    run_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    input_json TEXT NOT NULL,
    output_json TEXT,
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS resource_candidates (
    candidate_id TEXT PRIMARY KEY,
    resource_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    domain_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    access_method TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'discovered',
    evaluation_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_capability_map (
                resource_id TEXT,
                resource_key TEXT,
                capability_id TEXT,
                capability_name TEXT,
                health_relevance TEXT,
                suggested_agents TEXT,
                recommended_mcp TEXT,
                priority TEXT,
                recommended_adapter TEXT,
                recommended_access TEXT,
                mapping_confidence TEXT,
                mapping_basis TEXT,
                extension_requirements TEXT,
                source_sheet TEXT NOT NULL,
                PRIMARY KEY (resource_id, capability_id)
            );

CREATE TABLE IF NOT EXISTS resource_catalog_sources (
    resource_id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    source_url TEXT NOT NULL DEFAULT '',
    domains_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_discovery_log (
    entity_id TEXT PRIMARY KEY REFERENCES resource_ontology_entities(entity_id),
    source TEXT NOT NULL,
    query TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    discovered_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_ontology_entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    name TEXT NOT NULL,
    purpose TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(entity_type, canonical_name)
);

CREATE VIRTUAL TABLE IF NOT EXISTS resource_ontology_fts USING fts5(
    name,
    purpose,
    content='resource_ontology_entities',
    content_rowid='rowid',
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS resource_ontology_relations (
    relation_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    predicate TEXT NOT NULL,
    object_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    created_at TEXT NOT NULL,
    UNIQUE(subject_id, predicate, object_id)
);

CREATE TABLE IF NOT EXISTS resource_signals (
    entity_id TEXT PRIMARY KEY REFERENCES resource_ontology_entities(entity_id),
    repo_full_name TEXT NOT NULL,
    stars INTEGER,
    forks INTEGER,
    open_issues INTEGER,
    pushed_at TEXT,
    archived INTEGER,
    license_spdx TEXT,
    topics_json TEXT NOT NULL DEFAULT '[]',
    description TEXT NOT NULL DEFAULT '',
    etag TEXT NOT NULL DEFAULT '',
    http_status INTEGER,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_taxonomy (
                resource_id TEXT PRIMARY KEY,
                resource_type TEXT NOT NULL,
                access_method TEXT NOT NULL,
                auth_type TEXT NOT NULL,
                integration_grade TEXT NOT NULL,
                type_evidence TEXT NOT NULL DEFAULT '',
                access_evidence TEXT NOT NULL DEFAULT '',
                auth_evidence TEXT NOT NULL DEFAULT '',
                grade_evidence TEXT NOT NULL DEFAULT '',
                derived_at TEXT NOT NULL,
                manually_overridden INTEGER NOT NULL DEFAULT 0
            );

CREATE TABLE IF NOT EXISTS resources (
    resource_id TEXT PRIMARY KEY,
    domain_code TEXT,
    domain_name TEXT,
    module_code TEXT,
    module_name TEXT,
    resource_name TEXT NOT NULL,
    asset_category TEXT,
    function_description TEXT,
    tech_stack TEXT,
    original_license TEXT,
    source_url TEXT,
    resource_type TEXT,
    access_method TEXT,
    auth_type TEXT,
    connector_status TEXT NOT NULL DEFAULT '未评估',
    storage_target TEXT,
    update_frequency TEXT,
    verification_note TEXT,
    last_sync_time TEXT,
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS reusable_agents (
    agent_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    instruction TEXT NOT NULL,
    tools_json TEXT NOT NULL,
    source_task TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'review_required',
    review_note TEXT,
    usage_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_health_checks (
    check_id TEXT PRIMARY KEY,
    resource_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    status TEXT NOT NULL,
    http_status INTEGER,
    response_ms INTEGER,
    fingerprint TEXT,
    change_detected INTEGER NOT NULL DEFAULT 0,
    detail TEXT,
    checked_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_capmap_capability
                ON resource_capability_map(capability_id);

CREATE INDEX IF NOT EXISTS idx_capmap_mcp
                ON resource_capability_map(recommended_mcp);

CREATE INDEX IF NOT EXISTS idx_execution_events_task
                ON execution_events(task_id, started_at);

CREATE INDEX IF NOT EXISTS idx_execution_model_events_task
                ON execution_model_events(task_id, started_at);

CREATE INDEX IF NOT EXISTS idx_model_invocation_model
    ON model_invocation_log(model_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_model_registry_provider
    ON model_registry(provider, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_model_registry_status
    ON model_registry(verification_status, service_status);

CREATE UNIQUE INDEX IF NOT EXISTS idx_open_resource_official_url
    ON open_resource_registry(official_url) WHERE official_url != '';

CREATE INDEX IF NOT EXISTS idx_open_resource_status
    ON open_resource_registry(validation_status, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_resources_domain ON resources(domain_code, module_code);

CREATE INDEX IF NOT EXISTS idx_resources_name ON resources(resource_name);

CREATE INDEX IF NOT EXISTS idx_resources_status ON resources(connector_status);

CREATE INDEX IF NOT EXISTS idx_source_health_resource_time
    ON source_health_checks(resource_id, checked_at DESC);

CREATE INDEX IF NOT EXISTS idx_taxonomy_grade
                ON resource_taxonomy(integration_grade);

CREATE INDEX IF NOT EXISTS ontology_codes_entity ON ontology_codes(entity_id);
