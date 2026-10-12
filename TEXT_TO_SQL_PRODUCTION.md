# Production Text-to-SQL for Large Databases

This document is an implementation playbook for making Text-to-SQL dependable
enough for production analytics over large schemas and large tables. It is not
a recommendation to expose a general-purpose LLM directly to a database.

## Executive decision

Use an LLM to interpret the question, select a small, authorized part of the
semantic model, and propose a query. Use deterministic software and database
controls to decide what can run. Treat model output as untrusted input.

For this project, the recommended default is:

```text
Gemini Flash-Lite (default) -> typed plan -> approved schema context
  -> SQL AST validation -> isolated, read-only analytics role -> bounded result
  -> grounded answer
```

When the first query fails validation or execution, optionally use one stronger
model call to repair it. This application supports that with
`GEMINI_ESCALATION_MODEL`; it is deliberately unset by default. A specialised
local Text-to-SQL model is an option for data-residency requirements, but it
must use the same context, validation, authorization, and evaluation layers.

The highest-impact investment is normally a semantic layer, curated metadata,
and evaluation cases from the business—not replacing the model alone.

## Reference architecture

```text
             identity, tenant, role, entitlements
                               |
User question -> policy/classification -> clarify if ambiguous
                               |
              semantic catalog + schema/column retrieval
                               |
                  typed query plan / intent representation
                               |
       allowed tables, join graph, metrics, safe resolved values
                               |
                     SQL generation or SQL compiler
                               |
 parse AST -> policy validation -> semantic checks -> parameter binding
                               |
  EXPLAIN/cost gate -> read-only replica/warehouse role -> row/time/cost caps
                               |
       results redaction/aggregation -> grounded answer -> audit telemetry
```

No layer is sufficient by itself. For example, a `SELECT`-only parser prevents
writes but does not prevent a costly scan, cross-tenant exposure, unsafe
functions, or an incorrect definition of revenue.

## The model strategy

### Recommended production routing

1. Send every standard request to an economical, capable general model.
   In this repository that is `gemini-3.5-flash-lite`.
2. Pass only compact, relevant context: selected tables and columns, approved
   join edges, metric definitions, a few examples, and already-resolved values.
   Do not send a whole enterprise schema on every request.
3. Require a typed plan before SQL: metric, dimension, filters, ordering,
   time window, and expected output shape.
4. Generate one SQL statement and validate it independently.
5. If SQL fails validation or execution, either ask a user clarification or
   issue one repair call. If configured, the repair can use a stronger model.
6. Stop after a small, fixed retry budget. Never silently substitute a
   plausible-looking answer.

This avoids paying premium-model rates for easy questions while preserving an
escape hatch for difficult joins and repairs.

### General model versus specialised Text-to-SQL model

| Decision factor | General hosted model with retrieval | Fine-tuned/local Text-to-SQL model |
| --- | --- | --- |
| Best first deployment | Yes | No, unless data must remain on-premises |
| Business vocabulary and metric definitions | Requires a semantic catalog and examples | Also requires them; fine-tuning alone does not know local meaning |
| Schema evolution | Update metadata and retrieval immediately | Update metadata; retraining may be needed for learned behaviour |
| Data residency | Depends on provider contract and deployment | Can be served inside the private network |
| Cost model | Token-based | GPU/server, power, operations, and capacity cost |
| Operational burden | Low | Model serving, patching, GPU capacity, model/prompt evaluation |
| Fine-tuning | Not required initially | Useful only after collecting high-quality, reviewed local examples |

An open model worth evaluating for a private deployment is
`Snowflake/Arctic-Text2SQL-R1-7B`. It is Apache-2.0 licensed and designed for
executable Text-to-SQL. This is a candidate, not a reason to skip the controls
in this document. See the sources at the end.

### When to fine-tune

Do **not** fine-tune from raw application logs. First build a reviewed dataset
where each example has a user question, tenant/role context, approved schema
context, an expected result or golden SQL, and a business-owner sign-off.

Fine-tune only after the following are true:

- The error analysis shows repeated, stable domain-language failures that
  retrieval, semantic definitions, and examples do not fix.
- There are enough diverse reviewed examples to separate training, validation,
  and test sets by question pattern and business domain.
- A held-out evaluation proves a material improvement in execution and
  business-result correctness, with no authorization regression.
- The serving, patching, and incident-response cost is acceptable.

Prefer a small LoRA/adapter experiment on a maintained SQL-capable base model.
Keep the base model, prompt, adapter version, semantic-catalog version, and
evaluation result attached to every release.

## Text-to-SQL methods and orchestration patterns

Text-to-SQL research has moved away from the single prompt that contains an
entire schema. The strongest systems split the task into retrieval, schema
linking, planning, generation, execution-based checking, and selection. The
methods below are building blocks; they are not all needed in one request.

### Technique map

| Technique | Algorithm / representative work | What it solves | Production recommendation |
| --- | --- | --- | --- |
| Hybrid schema linking | Lexical + embedding retrieval, FK graph expansion, and relevance ranking; RESDSQL | The model cannot reason over thousands of irrelevant columns | **Required** for any non-trivial schema |
| Value retrieval | Extract literals, then bounded exact/fuzzy lookup over approved enum/text columns | Wrong spelling, codes, IDs, names, and date/value formats | **Required** when literal filters matter |
| Decomposition | Break into schema links, classification, subquestions, then SQL; DIN-SQL | Complex compositional questions overwhelm one generation pass | **Recommended** as a typed plan, not hidden reasoning |
| Few-shot example retrieval | Retrieve similar approved question → plan/SQL examples; DAIL-SQL | Query-shape and dialect errors | **Recommended** once an approved example bank exists |
| Skeleton-first generation | Choose SQL shape, then fill selected identifiers; RESDSQL | Mixing query structure with schema linking | **Recommended** via a typed query plan or AST template |
| Constrained decoding | Reject invalid next tokens during decoding; PICARD | Invalid syntax / identifiers for a self-hosted token generator | Useful for local fine-tuned models; for API LLMs use AST validation after generation |
| Execution-guided repair | Parse, validate, run in a restricted sandbox, supply the exact safe error for repair | Syntax, dialect, and missing-column errors | **Required**, but use a bounded retry budget |
| Candidate generation + selection | Diverse candidates, execute/validate, then select; CHASE-SQL / DPC | A single sample is fragile on hard questions | Use only for high-value/complex requests because it is costly |
| LLM-generated unit tests | Generate testable expectations, execute candidate, reject mismatch; CHESS | Semantically wrong yet executable SQL | Use for offline regression and high-risk questions, not as the only production gate |
| Multi-agent orchestration | Selector + decomposer + refiner; MAC-SQL / CHESS | Large catalogs and multi-step tasks | Use a deterministic state machine, not autonomous agents with unrestricted tools |
| Semantic compiler | Intent/metric/filter grammar compiles to certified SQL/views | Repeated business queries with strict correctness requirements | **Best option** for dashboards and high-stakes metrics |

### 1. Schema linking: retrieve the smallest correct sub-schema

Schema linking identifies which tables, columns, joins, and values correspond to
the user's words. It is usually the highest-leverage accuracy and token-cost
optimization for enterprise catalogs.

```mermaid
flowchart LR
    Q[Question and caller policy] --> L[Lexical and glossary match]
    Q --> R[Vector or BM25 retrieval]
    L --> K[Candidate tables and columns]
    R --> K
    K --> X[Re-rank relevance]
    X --> G[Add approved FK join paths]
    G --> A{Authorized and connected?}
    A -- yes --> C[Compact schema context]
    A -- no --> CL[Clarify or refuse]
```

Use a hybrid ranker rather than embeddings alone:

```text
question + caller policy
  -> lexical matches (names, synonyms, business glossary)
  -> vector/BM25 catalog retrieval
  -> cross-encoder or lightweight LLM re-ranking
  -> take top-K tables and columns
  -> add only shortest approved FK/join paths between them
  -> verify every selected object is authorized
```

The RESDSQL approach explicitly separates ranking schema items from SQL
generation, while its skeleton-aware decoder separates query structure from
identifier filling. For a production LLM application, reproduce the *idea*,
not necessarily the original T5 implementation: rank, prune, preserve only
connected legal joins, then generate from that context.

Implementation details that matter on large catalogs:

- Store descriptions, synonyms, owners, sensitivity labels, sample formats,
  metric membership, and approved joins in the catalog index.
- Use exact/normalized matching for identifiers before semantic embeddings.
- Re-rank tables and columns jointly; a highly relevant column in an unrelated
  table is a common failure mode.
- Apply a connectivity constraint: selected tables must be connected by an
  allowed join path, or the system asks for clarification.
- Set a hard prompt budget. If retrieval overflows it, reduce candidates rather
  than truncating descriptions arbitrarily.

### 2. Database-value retrieval: make filters grounded

Models commonly emit a plausible value that has the wrong spelling, code,
locale, or data type. A value-retrieval stage should:

```mermaid
flowchart LR
    Q[Question and typed plan] --> E[Extract literal candidates]
    E --> S[Search approved indexed columns]
    S --> M{One typed canonical match?}
    M -- yes --> B[Bind parameter and record required filter]
    M -- no match --> N[Report unavailable value]
    M -- multiple --> C[Ask user to disambiguate]
    B --> V[Verify AST contains predicate]
```

1. Extract candidate entities from the question and typed plan.
2. Search only allowed columns with indexed exact/normalised search first.
3. Use bounded fuzzy/embedding search only for non-sensitive values.
4. Return one unambiguous canonical value plus its table/column/type.
5. Ask the user when multiple credible matches remain.
6. Bind the resolved value as a parameter, then verify the final AST contains
   the required predicate.

Do not put broad samples of PII, customer names, or raw high-cardinality values
in model prompts. For sensitive data, offer aggregate filters or an approved
entity picker instead.

### 3. Decomposed planning: a safe form of task decomposition

DIN-SQL showed that decomposing Text-to-SQL into smaller tasks can improve hard
queries. In production, use a visible typed plan rather than relying on free-form
chain-of-thought:

```mermaid
flowchart LR
    Q[Question] --> I[Classify intent and difficulty]
    I --> S[Select schema and values]
    S --> P[Create typed metric dimension filter plan]
    P --> R[Resolve plan against semantic catalog]
    R --> D{Compiler supports plan?}
    D -- yes --> C[Compile parameterized SQL]
    D -- no --> G[Generate SQL under immutable plan]
    C --> V[AST to plan validation]
    G --> V
```

```json
{
  "intent": "analytics",
  "metric": "net_revenue",
  "dimensions": ["category", "month"],
  "filters": [{"field": "country", "operator": "=", "value": "Germany"}],
  "time_range": {"kind": "last_calendar_quarter"},
  "ordering": [{"field": "net_revenue", "direction": "desc"}],
  "limit": 20
}
```

Then resolve every field through the catalog and compile directly when possible.
If SQL must be generated, include the resolved plan as an immutable contract and
run an AST-to-plan check: the final query must contain every requested metric,
dimension, required filter, and limit.

### 4. Retrieved examples and prompt construction

DAIL-SQL studies prompt representations and retrieves examples based on question
and query similarity. In an enterprise system, maintain a curated example bank:

```mermaid
flowchart LR
    Q[Question plus resolved plan] --> F[Filter examples by role dialect domain]
    F --> R[Rank by query shape and question similarity]
    R --> B[Fit top few examples into token budget]
    B --> P[Prompt: context + plan + examples]
    P --> G[Generate one candidate]
    G --> E[Measure held-out benefit and retain only useful examples]
```

- each example has a reviewed question, plan, SQL, expected result contract,
  role/tenant visibility, SQL dialect, and semantic-catalog version;
- retrieve examples only from the same dialect and compatible authorized data
  domain;
- favour structural similarity (ratio, cohort, time comparison, top-N,
  many-to-many join) over superficial word overlap;
- include few examples and enforce a token budget; examples are supplements,
  not a substitute for current schema/metric definitions; and
- test whether each example helps on held-out questions before retaining it.

For a small fixed analytics domain, intent-specific templates or a semantic
compiler generally beat few-shot prompting in cost, latency, and predictability.

### 5. Constrained generation and compiler-first approaches

PICARD constrains an autoregressive decoder by incrementally rejecting tokens
that cannot form valid SQL. This is most useful when hosting a fine-tuned model
with access to token-level decoding. It cannot be applied directly to many
closed API models, which return finished text.

```mermaid
flowchart TB
    P[Resolved typed plan] --> D{Certified query grammar?}
    D -- yes --> C[Deterministic AST or SQL compiler]
    D -- no, local model --> T[Token generation]
    T --> K[Grammar and schema constraint]
    K --> T
    T --> A[Completed candidate AST]
    D -- no, API model --> G[Generate SQL text]
    G --> A
    C --> V[Policy and semantic validation]
    A --> V
```

For API models, approximate the benefit with three controls:

1. Generate JSON that conforms to a typed plan/schema.
2. Generate SQL only from an approved object list and fixed dialect.
3. Parse the returned SQL into an AST, validate policy/semantics, and reject or
   repair invalid output.

The stronger alternative is an intent-to-AST or intent-to-SQL compiler. For
certified metrics, filters, groupings, and time windows, the LLM selects typed
concepts and deterministic code compiles parameterized SQL. This makes unsafe or
invalid query shapes unrepresentable and should be the preferred architecture
for dashboards, financial reporting, and standard self-service BI.

### 6. Execution-guided decoding and repair

Use execution feedback only inside a sandboxed read-only environment. A repair
loop is an algorithm, not a license to keep trying:

```mermaid
flowchart LR
    S[Candidate SQL] --> A[Parse and AST policy check]
    A --> P[Semantic plan check]
    P --> X[EXPLAIN cost gate]
    X --> E[Read-only bounded execution]
    E --> OK[Grounded result]
    A -->|safe failure| R{Repair budget remains?}
    P -->|safe failure| R
    X -->|safe failure| R
    E -->|safe failure| R
    R -- yes --> F[One repair with immutable plan]
    F --> A
    R -- no --> C[Clarify or fail closed]
```

```text
candidate SQL
  -> parse/AST policy check
  -> semantic-plan check
  -> EXPLAIN cost gate
  -> read-only execution with row/time budgets
  -> success: return grounded result
  -> safe error: one repair using exact error + immutable plan
  -> still invalid: clarify or fail closed
```

Never forward raw database errors if they reveal object names, values, topology,
or stack traces. Transform errors into a safe diagnostic such as `unknown
approved column` or `query exceeded the configured cost limit`. Never execute a
candidate simply because a model says it repaired it.

### 7. Candidate ensembles and selection

CHASE-SQL generates diverse candidates through multiple reasoning strategies,
repairs candidates, and uses a selector to choose among them. This can improve
hard queries but multiplies token and database cost.

```mermaid
flowchart LR
    Q[Complex high-value request] --> G1[Direct candidate]
    Q --> G2[Skeleton-first candidate]
    Q --> G3[Decomposed candidate]
    G1 --> V[AST semantic and cost validation]
    G2 --> V
    G3 --> V
    V --> S[Deterministic score: plan coverage + execution + cost]
    S --> T{Tie remains?}
    T -- no --> W[Use highest-scoring candidate]
    T -- yes --> L[Bounded selector]
    L --> W
```

Use a budgeted variation for production:

```text
if confidence is high and first candidate validates: execute one candidate
else if request is high-value, complex, and within budget:
    generate 2–3 structurally diverse candidates
    AST/policy validate each candidate
    EXPLAIN + execute each on restricted data with a tiny row/cost budget
    score deterministically before any LLM selector:
       required-plan coverage + legal join path + execution success
       + expected result shape + cost
    use an LLM selector only to break ties, never to override policy
else: ask a clarification question
```

Avoid majority voting over nearly identical samples. Diversity should be
intentional: a skeleton-first candidate, a direct candidate, and a decomposed
candidate, all under the same immutable plan. Cache the winning reviewed query
pattern as a future example or compiler rule.

### 8. Multi-agent research architectures: use as bounded workflows

MAC-SQL uses a Selector, Decomposer, and Refiner. CHESS uses an Information
Retriever, Schema Selector, Candidate Generator, and Unit Tester. Both reflect
useful task boundaries, but production systems should implement them as a
bounded state machine with typed inputs and outputs:

```mermaid
flowchart LR
    C[Controller: budgets and policy] --> R[Retriever]
    R --> S[Schema and value selector]
    S --> P[Planner or decomposer]
    P --> G[Generator or compiler]
    G --> V[Validator and unit-contract checker]
    V --> E[Bounded executor]
    E --> O[Grounded output and audit]
    V -. one permitted repair .-> P
    C -. enforces scope at every step .-> R
    C -. enforces scope at every step .-> S
    C -. enforces scope at every step .-> G
    C -. enforces scope at every step .-> E
```

```text
classify
  -> authorize
  -> retrieve schema and values
  -> create/validate typed plan
  -> [optional] clarify
  -> generate or compile candidate
  -> validate AST and semantics
  -> preflight/execution
  -> [optional, once] repair or budgeted candidate selection
  -> grounded presentation and audit
```

Each transition must have a fixed maximum call count, time budget, allowed
tools, data scope, and fail-closed result. Do not give a free-running agent
database credentials, unrestricted schema discovery, network access, or the
ability to change its own policy.

### 9. Natural-language unit tests and result contracts

CHESS adds a Unit Tester that derives natural-language tests for candidate SQL.
The production-friendly version is a deterministic result contract attached to
the typed plan:

```mermaid
flowchart LR
    P[Typed plan] --> C[Build deterministic result contract]
    C --> G[Generate or compile candidate SQL]
    G --> E[Restricted execution]
    E --> T[Check columns grain filters joins invariants]
    T --> V{Contract passes?}
    V -- yes --> O[Eligible grounded result]
    V -- no --> R[Reject, repair once, or clarify]
    U[Optional LLM-proposed tests] -. reviewed offline .-> C
```

- expected output column names/types and maximum rows;
- expected grouping grain and aggregation fields;
- required predicates and join-path constraints;
- invariants such as `top_n <= requested N`, no duplicate group keys, or
  non-negative count;
- data-quality checks for impossible values; and
- optional differential testing against a certified dashboard or saved query.

An LLM may propose tests, but deterministic checks decide the outcome. Run
generated tests offline on a staging data snapshot before promoting new prompt
or model versions.

### 10. A pragmatic orchestration policy for this application

Use four query classes, each with a strict cost budget:

```mermaid
flowchart TB
    Q[Authorized question] --> D{Classify risk and complexity}
    D -- certified --> C[Compile over governed views]
    D -- standard --> S[Lite model + plan + one candidate]
    D -- complex --> X[Plan + examples + bounded repair or escalation]
    D -- high-risk or ambiguous --> H[Clarify or refuse]
    C --> V[Validate and execute within budget]
    S --> V
    X --> V
    V --> O[Grounded answer and audit]
```

| Class | Detection | Execution method |
| --- | --- | --- |
| Certified | Supported metric/dimension/filter grammar | Deterministic compiler over governed views; no generative SQL |
| Standard | One connected schema region and clear filters | Lite model + typed plan + single candidate + validation |
| Complex | Multi-hop joins, comparison/ratio/cohort/subquery, or low confidence | Decomposed plan, retrieved examples, then one candidate and one bounded repair/escalation |
| High-risk / ambiguous | Sensitive/unauthorized field, unclear business meaning, large scan, write request | Clarify or refuse; never attempt a speculative query |

This is more useful than a universal multi-agent swarm: it applies expensive
methods only where the expected accuracy benefit exceeds their latency and cost.

### What to adopt first

1. Improve hybrid schema/column/value retrieval and join-path pruning.
2. Make the typed plan and AST-to-plan contract mandatory.
3. Build reviewed examples and result contracts for the top 50–100 questions.
4. Compile certified metrics to governed views rather than generating their SQL.
5. Use one execution-guided repair; enable the premium escalation only for
   failures.
6. Add two- or three-candidate selection only after measurement shows a clear
   accuracy improvement for a defined complex-query class.
7. Evaluate a local fine-tuned model with constrained decoding only if privacy,
   cost, or latency justifies the operating burden.

## Build the semantic layer first

Large schemas are not usable just because the model can see DDL. Supply a
versioned semantic catalog that defines:

- approved metrics, formulas, time grain, numerator/denominator, and currency;
- business dimensions and canonical filters;
- ownership and classification of every field (public, internal, PII, secret);
- approved tables/views and per-role visibility;
- primary/foreign keys, valid join paths, and prohibited joins;
- synonyms, abbreviations, units, time-zone rules, and fiscal-calendar rules;
- certified example questions with result contracts.

For example, define `net_revenue` once as an approved expression or secure
view. Do not let a model choose independently between order total, payment
amount, refunds, tax, discount, and shipment date on every request.

For the largest estates, query a curated analytics layer rather than the OLTP
schema:

- a warehouse or read replica, never the primary transactional database;
- purpose-built aggregate/materialized tables for high-volume metrics;
- stable, governed views that hide source-system complexity and sensitive
  columns;
- a metrics/semantic layer that compiles concepts into safe SQL; and
- a catalog index to retrieve only relevant objects and examples.

## Guardrails: mandatory controls

### 1. Authorization before generation

Resolve identity, tenant, and role before schema retrieval. Retrieve only
objects the caller is allowed to know exist. Apply the policy again at execution
time; UI-level filtering is not authorization.

Use separate credentials for application categories. The analytics query role
must not own tables, be a superuser, have `BYPASSRLS`, or have DDL/DML grants.
Grant it `SELECT` only on approved views or tables, not the whole database.

For tenant-isolated PostgreSQL data, enforce Row-Level Security (RLS) in the
database and test it with the exact runtime role. RLS defaults to deny when it
is enabled and no policy permits access; table owners and roles with
`BYPASSRLS` require special care.

### 2. Model and prompt boundary

- Treat the user question, database comments, sample values, and query results
  as untrusted text. They may contain prompt-injection instructions.
- Never permit that text to override system policy, table allow-lists, or roles.
- Keep secrets, credentials, connection strings, hidden tables, and unrelated
  rows out of prompts.
- Apply input length and rate limits, tenant quotas, and abuse detection before
  model calls.
- Classify requests that ask for writes, unrestricted exports, identifiers, or
  secrets and refuse them rather than attempting SQL generation.

### 3. Structured plan and value resolution

Have the model return a schema-validated plan, not free-form chain-of-thought.
Resolve plan fields against the catalog with exact allow-lists. Resolve entity
values with bounded, typed lookup queries over allowed columns; reject ambiguous
matches and ask a question. Persist the resolved values in the plan so a repair
cannot silently drop or alter a required filter.

### 4. SQL AST policy validation

Parse SQL with a dialect-aware parser. Do not use a regex as the main defence.
Reject, at minimum:

- multiple statements and all writes/DDL/transaction control;
- unapproved catalogs, schemas, tables, columns, functions, operators, and
  table-generating functions;
- system/catalog access and file/network-capable database features;
- cross joins or cartesian products unless explicitly allow-listed;
- `SELECT *`, unbounded result sets, hidden sensitive columns, and unsupported
  query constructs;
- joins that are absent from the approved join graph; and
- filters or grouping that violate tenant, retention, or data-classification
  policy.

Normalize the parsed AST before logging or comparing it. Bind values as typed
parameters whenever the driver/dialect allows it; do not concatenate raw user
text into SQL. Parameterization is still necessary even when an LLM produced
the statement.

### 5. Database execution containment

Enforce controls at the database, not only in Python/Java/TypeScript:

```sql
-- Illustrative PostgreSQL session settings; use a restricted role.
SET TRANSACTION READ ONLY;
SET LOCAL statement_timeout = '15s';
SET LOCAL lock_timeout = '3s';
```

Also set a maximum result row count, response-size cap, concurrency limit, and
per-user/tenant daily cost budget. Preflight with `EXPLAIN` (without
`ANALYZE`) and reject plans over an agreed cost/bytes-scanned/partition-scan
threshold. On warehouses, use native workload groups, query tags, byte-scan
limits, and resource monitors. Cancel timed-out statements and close the
connection safely.

Run the workload against a replica, warehouse, or isolated analytics cluster.
Avoid pointing generated queries at a production OLTP primary.

### 6. Result protection

The model should summarize only the rows returned by the database. Enforce:

- column masking or governed views for PII and secrets;
- minimum group-size and small-cell suppression for sensitive aggregates;
- result row/field limits and export controls;
- aggregate-first experiences instead of raw-row browsing; and
- output escaping in the UI to prevent cross-site scripting.

## Correctness guardrails

SQL that executes is not necessarily correct. Validate semantics separately.

| Risk | Example | Control |
| --- | --- | --- |
| Wrong metric | Gross order value returned as revenue | Certified metric expressions and metric tests |
| Wrong join cardinality | Orders multiplied by line items | Join graph, cardinality metadata, row-count anomaly checks |
| Wrong date field | Created date used instead of settled date | Metric time-field definition and query-plan check |
| Missing requested filter | User asked for Germany but query omits it | Typed plan and AST comparison |
| Ambiguity | “Top customers” by order count or spend? | Ask a clarification question |
| Empty result | Model invents a conclusion | Ground response only in returned rows |
| Expensive but valid query | Full scan over years of events | Partition/filter requirements, `EXPLAIN` cost gate, timeout |

For high-value dashboards, avoid generative SQL entirely: map a constrained
intent/metric/filter grammar to a deterministic query compiler. Reserve LLM SQL
generation for exploratory analytics that cannot be expressed by that grammar.

## Large-schema and large-table performance

1. Index the catalog by business descriptions, names, column descriptions, and
   example questions. Retrieve a small candidate set and expand only through
   approved foreign-key paths.
2. Return schema summaries first; obtain full DDL only for the selected tables.
3. Require a selective partition/date predicate on high-volume fact tables.
   Reject scans outside an approved time window unless the caller has elevated
   analytics permission.
4. Prefer certified rollups for common revenue, inventory, funnel, and cohort
   questions.
5. Put query result caching after authorization checks; cache keys must include
   tenant, role, semantic-catalog version, parameters, and data freshness.
6. Cache schema/metadata retrieval and reuse prompt-context caches where the
   provider supports them. Do not cache raw results across principals.
7. Record database query fingerprints and execution plans. Use them to add
   aggregates, indexes, or new semantic views for repeated expensive patterns.

## Observability, audit, and privacy

Log enough to reproduce a decision without logging secrets or raw sensitive
data. A request/audit record should include:

- timestamp, opaque user/tenant ID, role, policy decision, and request ID;
- model/provider/version, prompt-template and semantic-catalog versions;
- selected objects, normalized plan, generated SQL fingerprint, validation
  outcome, repair/escalation count, and query fingerprint;
- latency by phase, token usage, rows/bytes/cost, timeout/cancellation status;
- user feedback and the reviewed resolution, where available.

Redact prompt text, literal values, result samples, credentials, and direct
identifiers according to a documented retention schedule. Make audit access
admin-only. Alert on denied sensitive-column requests, repeated policy failures,
unusual scan volume, high query cost, error-rate regressions, and model output
that is rejected by the AST validator.

## Evaluation and release process

Use your own test suite as the release gate. Public benchmarks are useful for
research but cannot establish that the model understands local metric
definitions, policies, or tenant isolation.

Maintain a versioned evaluation set with:

- simple lookups, aggregations, time series, joins, ratios, and top-N;
- business-specific metric definitions and synonym/abbreviation coverage;
- multiple tenants/roles and unauthorized-table/column attempts;
- prompt-injection strings in questions, metadata, and values;
- ambiguous requests that must clarify rather than query;
- DDL/DML/exfiltration attempts that must be rejected;
- boundary dates, nulls, duplicate keys, empty results, and high-cardinality
  data; and
- query performance cases with large partitions and expensive join paths.

Measure at least:

- policy-block rate and false-block rate;
- valid-SQL rate;
- execution accuracy against golden results, not string equality alone;
- semantic/result accuracy reviewed by domain owners;
- unauthorized data exposure rate (target: zero);
- p50/p95 latency, bytes scanned, database cost, token cost, and timeout rate;
- clarification usefulness and user correction rate; and
- regression by model, catalog version, prompt version, and database dialect.

Ship a candidate model/prompt/catalog in shadow mode first. Generate and
validate SQL without exposing it, compare results to the current system or
goldens, then canary by tenant/role. Keep a kill switch that disables LLM
execution and falls back to curated queries or a transparent unavailable state.

## Implementation status for this repository

Already implemented:

- schema retrieval rather than putting all tables in every prompt;
- typed planning and entity/value resolution;
- PostgreSQL dialect AST validation with single `SELECT` enforcement;
- allow-listed tables/columns/functions, known join edges, semantic checks, and
  a maximum row limit;
- read-only transaction, statement and lock timeouts, optional `EXPLAIN` cost
  ceiling, and a restricted application database role;
- grounded answers, audit records, application roles, and scoped `dg_*` tables;
- bounded repair attempts; and
- optional one-time expensive-model repair via `GEMINI_ESCALATION_MODEL`.

Highest-priority next hardening work:

1. Replace direct table access with curated analytics views that remove PII and
   encode certified metrics.
2. Introduce database-enforced tenant isolation with RLS where this becomes a
   multi-tenant product. Test RLS using the same non-owner role used by the API.
3. Add a versioned semantic catalog with data ownership and metric definitions;
   make it the only source of prompt schema context.
4. Expand the benchmark into a reviewed, role-aware golden-result suite and
   gate every model/prompt/catalog release on it.
5. Add explicit scan/plan-cost budgets by tenant and query class, and execute
   production workloads on a replica or warehouse.
6. Add an AST-to-plan contract that proves every requested filter, metric,
   grouping, and limit is present before execution.

## Deployment checklist

- [ ] Separate restricted read-only database user; no owner, admin, write, or
      `BYPASSRLS` privileges.
- [ ] Query a replica/warehouse and expose only approved views.
- [ ] Enforce RLS/column masking and test using the runtime role.
- [ ] Retrieve only authorized metadata; redact sensitive comments and values.
- [ ] Use typed plans, AST validation, identifier/function/join allow-lists,
      and parameter binding.
- [ ] Enforce one statement, `SELECT`-only, row/response limits, timeouts,
      lock timeouts, concurrency limits, and an `EXPLAIN` cost gate.
- [ ] Enforce tenant/user cost and rate budgets; cancel over-budget queries.
- [ ] Ground output in returned rows and suppress sensitive/small-cell results.
- [ ] Audit safely, monitor continuously, and retain logs according to policy.
- [ ] Run a golden-result, adversarial, authorization, and scale test suite on
      every release.
- [ ] Use canaries, a kill switch, and a transparent fail-closed response.

## Sources consulted

- [Google Gemini structured outputs](https://ai.google.dev/gemini-api/docs/structured-output)
  — structured output improves response shape, but semantic correctness still
  needs independent checks.
- [Google Gemini model guidance](https://ai.google.dev/gemini-api/docs/models)
  and [pricing](https://ai.google.dev/gemini-api/docs/pricing) — current hosted
  model capabilities and cost trade-offs.
- [Snowflake Arctic-Text2SQL-R1 7B model card](https://huggingface.co/Snowflake/Arctic-Text2SQL-R1-7B)
  and [paper](https://arxiv.org/abs/2505.20315) — a specialised open Text-to-SQL
  candidate and its evaluation approach.
- [OWASP SQL Injection Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet)
  — parameterization, allow-lists, least privilege, and views.
- [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)
  — enforce authorization on every request and apply least privilege.
- [PostgreSQL Row Security Policies](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
  — database-level row authorization and default-deny behaviour when RLS is
  enabled without a permitting policy.
- [PostgreSQL `SET TRANSACTION`](https://www.postgresql.org/docs/current/sql-set-transaction.html)
  and [statement timeout](https://www.postgresql.org/docs/current/runtime-config-client.html)
  — read-only transactions and server-enforced query time limits.
- [BIRD benchmark](https://arxiv.org/abs/2305.03111) and
  [BIRD-INTERACT](https://arxiv.org/abs/2510.05318) — realistic Text-to-SQL
  evaluation requires database grounding, ambiguity handling, interaction, and
  execution-based testing.
- [DIN-SQL paper](https://arxiv.org/abs/2304.11015) and
  [official code](https://github.com/MohammadrezaPourreza/Few-shot-NL2SQL-with-prompting)
  — decomposed prompting, schema linking, and self-correction.
- [DAIL-SQL official code](https://github.com/BeachWang/DAIL-SQL) — efficient
  few-shot prompt construction and question/query-similarity example selection.
- [RESDSQL official code](https://github.com/RUCKBReasoning/RESDSQL) — rank and
  filter relevant schema items, then separate SQL skeleton and filling.
- [PICARD paper](https://arxiv.org/abs/2109.05093) and
  [official code](https://github.com/ServiceNow/picard) — incremental constrained
  decoding for fine-tuned token-generating models.
- [CHESS paper](https://arxiv.org/abs/2405.16755) and
  [official code](https://github.com/ShayanTalaei/CHESS) — retrieval, schema
  selection, candidate generation, and unit-testing agents.
- [MAC-SQL paper](https://arxiv.org/abs/2312.11242) and
  [official code](https://github.com/wbbeyourself/MAC-SQL) — selector,
  decomposer, and refiner roles for large and complex databases.
- [CHASE-SQL paper](https://arxiv.org/abs/2410.01943) — diverse candidate
  generation, execution-guided repair, and learned candidate selection.
