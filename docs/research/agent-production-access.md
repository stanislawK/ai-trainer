# Research — Read-only production access for agents

| | |
|---|---|
| Ticket | #793 |
| Read on | 2026-12-20 |
| Feeds | ADR-0023, ADR-0030, ADR-0036; future production diagnostics tickets |

## Questions

1. How can an agent discover which release is running and whether deployment succeeded?
2. Can an agent read production telemetry with a Grafana Cloud credential that cannot change it?
3. How can an agent read selected application facts through the existing public ingress?
4. Which alternatives would expose more than diagnostics require?

## Findings

### 1. GitHub deployment records

- GitHub documents `GET /repos/{owner}/{repo}/deployments`, filterable by environment, and `GET /repos/{owner}/{repo}/deployments/{deployment_id}/statuses`. Both accept fine-grained credentials granted repository Deployments read permission; public resources can be read anonymously. ([Deployments](https://docs.github.com/en/rest/deployments/deployments), [deployment statuses](https://docs.github.com/en/rest/deployments/statuses?apiVersion=2026-03-10), read 2026-12-20.)
- [ADR-0023](../adr/0023-production-deployment-and-release.md) gives the owner sole control of release and prohibits agent deployment API calls. Deployment records could expose release SHA and reported outcome without contacting the host if that invariant were amended to explicitly permit only these GET operations. The records describe reported deployment state; a separate health observation would establish whether production is serving traffic.

### 2. Grafana Cloud telemetry and alert state

- A Cloud Access Policy token has scopes and an organization or stack realm. The least-privilege candidate is a policy for this stack with the three required read scopes and a separate token from the Alloy ingestion credential. The policy scopes constrain permitted service actions, and the token can be used as the password with the service tenant ID in HTTP Basic authentication. A Cloud Access Policy does not grant Grafana instance HTTP API access; that API uses service accounts. ([Access policies](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/), [using access policy tokens](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/using-an-access-policy-token/), read 2026-12-20.)

| Signal | Proposed scope and documented read operation | Source and read date |
|---|---|---|
| Logs | `logs:read`; Loki `GET /loki/api/v1/query_range` over a bounded time interval using LogQL. | [Loki HTTP API](https://grafana.com/docs/loki/latest/reference/loki-http-api/), [scope reference](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/), 2026-12-20 |
| Metrics | `metrics:read`; Prometheus-compatible Mimir `GET <prometheus-http-prefix>/api/v1/query` and `GET <prometheus-http-prefix>/api/v1/query_range` with PromQL. | [Mimir HTTP API](https://grafana.com/docs/mimir/latest/references/http-api/), [scope reference](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/), 2026-12-20 |
| Traces | `traces:read`; Tempo `GET /api/search` and `GET /api/traces/<traceID>`. | [Tempo HTTP API](https://grafana.com/docs/tempo/latest/api_docs/), [scope reference](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/), 2026-12-20 |
| Alerts | `alerts:read` for stack alerts; `alert-state-history:read` for Grafana Cloud's log-based alert history. The documented Grafana-managed history alternative is `GRAFANA_ALERTS` via the metrics query API if Prometheus history is configured. The scope reference does not establish the URL and credential for current Grafana-managed alert state in our stack. | [Scope reference](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/), [state history configuration](https://grafana.com/docs/grafana/latest/alerting/set-up/configure-alert-state-history/), 2026-12-20 |

The hosted service's instance details are required for its query endpoint and username. The vendor documents that connection procedure, which does not establish the values for this deployment. ([Using access policy tokens](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/using-an-access-policy-token/), read 2026-12-20.) [ADR-0030](../adr/0030-production-observability-on-grafana-cloud.md) currently permits only Alloy credentials and prohibits agent Grafana sign-in or API calls. Its telemetry invariants allow opaque user IDs in logs, so any future agent-facing output should omit them. No production telemetry was queried in this research.

### 3. App read routes through existing ingress

- [ADR-0023](../adr/0023-production-deployment-and-release.md) puts Caddy behind Cloudflare with zone-level Authenticated Origin Pulls, leaving app and database ports internal. Cloudflare documents origin authentication using the zone's uploaded certificate ([Cloudflare zone-level AOP](https://developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull/set-up/zone-level/), read 2026-12-20).
- [ADR-0036](../adr/0036-knowledge-ingestion-at-scale.md) authorizes staging and listing by expiring hashed bearer token, rechecking active status and `ADMIN_EMAILS` on every request. The [knowledge client](../../scripts/knowledge_client.py) reads its URL and token from the environment, validates its base URL and lists source metadata. This existing route demonstrates the code pattern for a narrow read route, independent of any proposed diagnostics access.
- **Connectivity today (2026-12-20): unconfirmed.** The command `uv run python scripts/knowledge_client.py list` exited 2 before running because the uv cache lock could not be created in the sandbox. Invoking its existing ticket environment directly (`.venv/bin/python scripts/knowledge_client.py list`) reached the client and returned exit 3, `KNOWLEDGE_API_TOKEN is not set`. No production request occurred. The client deliberately stops before making a request when the owner has supplied no token. The authorized command should be rerun with the production HTTPS URL and owner-provided token in its environment, recording only outcome and response shape.

### 4. Alternatives

- A production read-only SQL role would still require connectivity to the private Postgres service and could expose athlete records through arbitrary queries. That crosses the host boundary in [ADR-0023](../adr/0023-production-deployment-and-release.md) and lacks the per-request projection and access checks a dedicated app route can implement.
- Restoring a production backup for agent analysis creates a separate copy of production data, including information unrelated to diagnostics. Its snapshot could also be older than the incident being investigated. Keep backups for their recovery purpose described in [ADR-0023](../adr/0023-production-deployment-and-release.md).
- Grafana MCP provides a read-only switch and configurable tool categories, while preserving data queries in read-only mode. ([Upstream tool configuration](https://github.com/grafana/mcp-grafana/blob/main/docs/sources/configure/enable-and-disable-tools.md), read 2026-12-20.) A narrowly scoped HTTP client is a smaller candidate for the known query needs and avoids introducing a general Grafana tool surface. Any Grafana agent integration also requires an amendment of [ADR-0030](../adr/0030-production-observability-on-grafana-cloud.md).

## Recommendations for this project

- Propose an ADR-0023 amendment permitting only deployment-record GETs for the production environment, with a repository-specific read credential if required. Preserve owner-only release authority (PRD 0014 G12).
- Propose a separate stack-restricted Cloud Access Policy with read scopes for logs, metrics and traces. Add alert permissions only after establishing the endpoint and minimum authorization. Amend ADR-0030 explicitly before provisioning a token or permitting calls. Keep the ingestion credential separate. Provide bounded, allowlisted query templates, small result limits and redacted output to support the telemetry requirements of ADR-0030 and the production reliability goals in PRD 0014 G12–G14 while minimizing athlete-data exposure.
- Use app-specific HTTPS routes only where facts are absent from deployment records or safe telemetry. Take the ADR-0036 token verification pattern as a starting point, with a separate read-only diagnostics scope, expiry, revocation, per-request authorization, rate and response limits, and aggregate fields. Agree exact routes, purpose and access rules through `/update-docs` before implementing them.

## Open questions

- Knowledge-client live reachability through Cloudflare: owner supplies the production URL and token for the existing list command, records exit and response shape, and verifies that the request reached the proxied hostname. The present attempt cannot establish this.
- Alert state: which authorized route exposes current firing/pending Grafana-managed rules and historical transitions for this stack, and which read-only capability is required? Owner to inspect stack settings and confirm the exact query endpoint and credential types with a later authorized read-only check.
- Which deployment statuses accurately reflect the running digest and how fresh must the independent health observation be?
- What exact query and application projections should be allowed, for what lookback and result limits? Confirm against actual diagnostic tasks and review privacy before enabling access. Verify write rejection and credential separation in a later implementation ticket.

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| [GitHub deployments and statuses](https://docs.github.com/en/rest/deployments/deployments), [statuses](https://docs.github.com/en/rest/deployments/statuses?apiVersion=2026-03-10) | Official docs | 2026-12-20 |
| [Grafana Cloud access policies](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/), [using tokens](https://grafana.com/docs/grafana-cloud/platform/security-and-account-management/security-and-access/authentication-and-permissions/access-policies/using-an-access-policy-token/) | Official docs (also retrieved through Context7) | 2026-12-20 |
| [Loki HTTP API](https://grafana.com/docs/loki/latest/reference/loki-http-api/), [Mimir HTTP API](https://grafana.com/docs/mimir/latest/references/http-api/), [Tempo HTTP API](https://grafana.com/docs/tempo/latest/api_docs/) | Official docs | 2026-12-20 |
| [Grafana alert state history](https://grafana.com/docs/grafana/latest/alerting/set-up/configure-alert-state-history/) | Official docs | 2026-12-20 |
| [Grafana MCP tool configuration](https://github.com/grafana/mcp-grafana/blob/main/docs/sources/configure/enable-and-disable-tools.md) | Upstream docs | 2026-12-20 |
| [Cloudflare zone-level AOP](https://developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull/set-up/zone-level/) | Official docs | 2026-12-20 |
| [ADR-0023](../adr/0023-production-deployment-and-release.md), [ADR-0030](../adr/0030-production-observability-on-grafana-cloud.md), [ADR-0036](../adr/0036-knowledge-ingestion-at-scale.md), [PRD 0014](../prd/0014-ai-training-companion.md), [knowledge client](../../scripts/knowledge_client.py) | Project decisions and code | 2026-12-20 |
