# Resource Expansion Agents

The resource-expansion workflow is exposed by the `resource-expansion-agents`
MCP server and the local gateway's `/api/resource-agents` endpoints. Workflow
state is stored in the shared SQLite registry (`resource_registry/registry.db`).

## Agent responsibilities

1. **Resource Intelligence Agent** accepts an operator-discovered resource,
   stores its source and access evidence, and can ask the configured local
   Ollama model to classify it as `candidate`, `investigate`, or `defer`.
   Assessments are proposals, not verification.
2. **MCP Builder Agent** accepts only a candidate assessment and a supplied,
   public HTTPS REST endpoint. It creates a read-only MCP scaffold with a
   response-size limit, checks Python syntax/AST, and stages its manifest in
   `mcp_registry_entries`.
3. **Resource Monitor Agent** checks a bounded batch of registered HTTPS
   resource URLs using HEAD requests only. It records status, latency,
   ETag/Last-Modified/Content-Type fingerprints, and changes.
4. **Knowledge ingestion** stores caller-supplied entities, relations, and
   events idempotently. Each record requires evidence and is linked to a
   registered resource, its URL, and license metadata.

## Lifecycle

`discovered → candidate / investigate / defer → review_required →
approved_for_manual_release`

Only a local operator can approve a connector, and an approval note is
required. Approval does not modify `config/mcp_servers.json`, run generated
code, or enable the connector. Local code review, license/API verification,
contract tests, and an explicit manual registry change remain required.

## MCP tools

- `resource_expansion_status`
- `discover_resource`
- `discover_resources_from_gap`（从难题或能力缺口自动提出公开资源候选）
- `evaluate_resource_candidate`
- `build_connector_scaffold`
- `monitor_registered_sources`
- `ingest_knowledge_records`

`scripts/agent_resource_onboarding.py` remains the batch Resource Intelligence
workflow for the existing 619-row resource assessment report. The online
workflow uses the same validated local-Qwen assessment function for a single
candidate. Model failures are surfaced and do not silently produce a decision.

The first builder implementation generates read-only REST scaffolds only. It
does not crawl arbitrary sites, execute generated code, install dependencies,
or claim that a candidate is connected. The current monitor checks registered
URLs; it does not yet monitor API schemas or schedule background polling.

The broader Ark chat agents remain coordinated by the master agent. Their MCP
tool access is shared and independent of the resource-expansion workflow.

## Internet research and reusable agents

The `internet-research` MCP server exposes fixed, read-only searches against
Europe PMC, Crossref, OpenAlex, and Wikipedia, plus a bounded public-HTTPS page
reader. The master can route difficult or out-of-catalog questions to the
Internet Research Agent. Search results are untrusted data and are not treated
as instructions or verified conclusions. The page reader rejects IP literals,
localhost, credentials, redirects and non-text responses; DNS-global checks are
opt-in (`GLOBALBRAIN_STRICT_DNS=true`) for environments without a transparent proxy.

`discover_resources_from_gap` closes the loop in the other direction: a hard
question becomes structured, URL-validated candidate records that enter the
same review queue as operator-submitted candidates. A small model may propose
services without a public API, so the assessment quality gate can still downgrade
them to `investigate`.

After a non-trivial task with successful MCP evidence, the master may store a
code-free reusable-agent proposal in the `reusable_agents` table. A local
operator reviews it in the resource-autonomy console before activation. An
active learned agent is routed by the master on later conversations and can
call only the exact MCP server/tool pairs that succeeded in the source task.
The profile cannot execute code, install software, or add tools. Proposal and
approval operations are recorded in the resource-agent run log.

Approved profiles are also exposed by the `learned-agents` MCP server:
`list_learned_agents` and `invoke_learned_agent(agent_id, task)` let any MCP
client reuse them directly, with the same tool allow-list and no recursive
learned-agent calls. Approval takes effect immediately without a gateway
restart. Automatic activation is opt-in via
`GLOBALBRAIN_AUTO_APPROVE_LEARNED_AGENTS=true`; the default remains human review.

## Resource catalogue utilisation

The `resource-registry` and `resource-bridge` MCP servers make all 619 workbook
rows usable without pretending they are live APIs. The registry server adds
taxonomy filters, per-resource callability diagnosis, capability/MCP catalogues
and a coverage report. The bridge returns an actionable plan for any resource:
L3 names the real MCP tool to call, L2 points to the review and adapter workflow,
L1 gives install guidance, and L0 is marked reference-only.
`find_resources_for_task` ranks the catalogue from a Chinese natural-language
task; `export_resource_catalog` provides a compact structured view.
Specialist agents may use these tools to discover *which* resources exist and
*how* they can be used, but a catalogue hit is never evidence of a live result.
