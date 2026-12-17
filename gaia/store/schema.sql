-- Gaia SQLite substrate schema
-- Version: 2.0 (workspace/project rename: workspaces=organizational container, projects=git-bearing project)
--
-- Patterns inspired by engram (https://github.com/koaning/engram), MIT License.
-- No runtime dependency on engram; patterns lifted with attribution (see NOTICE.md).
--
-- Vocabulary:
--   workspaces -- organizational containers (e.g. "me", "bildwiz", "qxo"). May contain
--                 0..N projects. The workspace root usually does NOT have its own .git.
--   projects   -- git-bearing source repositories within a workspace (formerly "repos").
--                 Each project belongs to exactly one workspace.
--
-- All child tables segmented by `workspace` (FK -> workspaces.name). Project-scoped
-- child tables also carry a `project` column (FK -> projects(workspace, name)).
-- ON DELETE CASCADE propagates workspace deletion to all child rows.
--
-- Ownership annotations per column:
--   -- scanner-owned: written by the reconciler/scanner on each scan cycle
--   -- agent-owned:   written by domain agents (developer, platform-architect, etc.)

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- workspaces: organizational containers (formerly `projects` in v1 schema).
-- A workspace may contain zero or more git-bearing projects.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS workspaces (
    name          TEXT NOT NULL PRIMARY KEY,  -- workspace name (canonical: host/owner/repo or directory basename)
    identity      TEXT,                       -- identity: for git-bearing workspace = git remote URL normalized lowercase; for organizational workspace = name; scanner-owned
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),  -- scanner-owned
    last_scan_at  TEXT,                       -- ISO8601 timestamp of last successful `gaia scan` run; NULL = never scanned; v7
    status        TEXT NOT NULL DEFAULT 'active',  -- 'active' | 'missing' | 'retired'. 'missing' = the Gaia install footprint disappeared (workspace demoted; scanner-owned, v17). 'retired' = hidden from listings, rows kept; set by `gaia workspace retire` and `gaia workspace curate`, cleared only by `gaia workspace declare`; v66
    missing_since TEXT,                        -- ISO8601 timestamp when status set to 'missing'; NULL if active; scanner-owned; v17
    root_path     TEXT                         -- absolute workspace root, set only by `gaia workspace declare` (`gaia workspace retire` releases it, `retire --undo` restores it); non-NULL marks a declared workspace; anchors <root_path>/.project-worktrees; v55
);

CREATE INDEX IF NOT EXISTS idx_workspaces_identity ON workspaces(identity);
CREATE INDEX IF NOT EXISTS idx_workspaces_status ON workspaces(status);

-- ---------------------------------------------------------------------------
-- workspace_aliases: a retired workspace name and the workspace it now means
-- (v60). Written only by `gaia workspace retire`, which re-keys what the alias
-- owned and leaves its history rows keyed to it; readers of `target` also read
-- rows keyed to `alias`. `ledger` is the undo ledger of that retire. Declaring
-- the alias name again (`gaia workspace declare`) drops its row.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS workspace_aliases (
    alias      TEXT NOT NULL PRIMARY KEY,
    target     TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    ledger     TEXT
);

CREATE INDEX IF NOT EXISTS idx_workspace_aliases_target ON workspace_aliases(target);

-- ---------------------------------------------------------------------------
-- projects: git-bearing source projects within a workspace (formerly `repos`).
-- A project is the unit of code -- it has a git remote, primary language, etc.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS projects (
    workspace        TEXT NOT NULL,  -- FK -> workspaces.name
    name             TEXT NOT NULL,  -- project name (basename); scanner-owned
    role             TEXT,           -- e.g. 'backend', 'frontend', 'library', 'infra'; agent-owned
    remote_url       TEXT,           -- git remote URL (raw, unnormalized); scanner-owned
    platform         TEXT,           -- 'github', 'bitbucket', 'gitlab', etc.; scanner-owned
    primary_language TEXT,           -- detected primary language; scanner-owned
    scanner_ts       TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    topic_key        TEXT,           -- optional dimension key for upsert disambiguation; scanner-owned
    group_name       TEXT,           -- optional group/team within the workspace (workspace->group->repo, AC-2); scanner-owned
    path             TEXT,           -- absolute path on disk to the project root; scanner-owned (findability: project -> path + workspace)
    status           TEXT NOT NULL DEFAULT 'active',  -- 'active' | 'missing'; scanner-owned (soft-delete)
    missing_since    TEXT,           -- ISO8601 timestamp when status set to 'missing'; NULL if active; scanner-owned
    project_identity TEXT,           -- the project's identity (normalized remote host/owner/repo > git-common-dir realpath > realpath path, v64); a second clone of the remote is a 'copy' facet of this row, not a row; scanner-owned. NULL allowed for legacy/uninitialized rows. The partial unique index idx_projects_identity collapses the SAME physical repo scanned from different workspaces/roots into ONE row. See workspace-identity brief M1-T2.
    description      TEXT,           -- human-authored summary/purpose of the project; agent-owned. Never written by the scan path (gaia.store.writer._PROJECTS_AGENT_OWNED); survives any number of scanner rescans unchanged. Added v23 (workspace-identity brief M3-T9).
    superseded_by    TEXT,           -- points to the successor project_identity after a 'movido' adjudication; NULL until then. Column added v25 (scan-v2 SV1); populated in SV4.
    PRIMARY KEY (workspace, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_projects_workspace ON projects(workspace);
CREATE INDEX IF NOT EXISTS idx_projects_topic_key ON projects(topic_key);
-- Note: idx_projects_identity (partial UNIQUE on project_identity) is NOT
-- declared here. It references the project_identity column, which on an
-- existing (pre-v18) DB does not yet exist when this CREATE TABLE IF NOT EXISTS
-- short-circuits -- declaring the index here would parse-fail with "no such
-- column: project_identity" during bootstrap of a legacy DB. The index is
-- created by scripts/migrations/v17_to_v18.sql (existing DBs, after the ALTER)
-- and by v17_to_v18_fresh.sql (fresh installs, after schema.sql added the
-- column). Same convention as idx_memory_class_status (see L669) and the
-- episodes tier indexes (L579).

-- ---------------------------------------------------------------------------
-- apps: deployed applications (services, jobs, functions, etc.)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS apps (
    workspace   TEXT NOT NULL,  -- FK -> workspaces.name
    project     TEXT NOT NULL,  -- FK -> projects.name within the same workspace
    name        TEXT NOT NULL,  -- app/service name; scanner-owned
    kind        TEXT,           -- 'service', 'job', 'function', 'cronjob'; scanner-owned
    description TEXT,           -- human description; agent-owned
    status      TEXT,           -- 'active', 'deprecated', 'planned'; agent-owned
    topic_key   TEXT,           -- optional dimension key for upsert disambiguation; scanner-owned
    scanner_ts  TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_apps_workspace ON apps(workspace);
CREATE INDEX IF NOT EXISTS idx_apps_status ON apps(status);
CREATE INDEX IF NOT EXISTS idx_apps_topic_key ON apps(topic_key);

-- ---------------------------------------------------------------------------
-- libraries: shared library packages within the workspace
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS libraries (
    workspace  TEXT NOT NULL,  -- FK -> workspaces.name
    project    TEXT NOT NULL,  -- FK -> projects.name within the same workspace
    name       TEXT NOT NULL,  -- library/package name; scanner-owned
    version    TEXT,           -- current version; scanner-owned
    language   TEXT,           -- primary language; scanner-owned
    scanner_ts TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_libraries_workspace ON libraries(workspace);

-- ---------------------------------------------------------------------------
-- services: infrastructure-level services (APIs, databases, queues, etc.)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS services (
    workspace   TEXT NOT NULL,  -- FK -> workspaces.name
    project     TEXT NOT NULL,  -- FK -> projects.name within the same workspace
    name        TEXT NOT NULL,  -- service name; scanner-owned
    kind        TEXT,           -- 'api', 'database', 'queue', 'cache', 'storage'; scanner-owned
    description TEXT,           -- human description; agent-owned
    status      TEXT,           -- 'active', 'deprecated', 'planned'; agent-owned
    topic_key   TEXT,           -- optional dimension key for upsert disambiguation; scanner-owned
    scanner_ts  TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_services_workspace ON services(workspace);
CREATE INDEX IF NOT EXISTS idx_services_status ON services(status);
CREATE INDEX IF NOT EXISTS idx_services_topic_key ON services(topic_key);

-- ---------------------------------------------------------------------------
-- features: feature flags and feature-level metadata
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS features (
    workspace   TEXT NOT NULL,  -- FK -> workspaces.name
    project     TEXT NOT NULL,  -- FK -> projects.name within the same workspace
    name        TEXT NOT NULL,  -- feature name / flag key; scanner-owned
    status      TEXT,           -- 'active', 'deprecated', 'planned'; agent-owned
    description TEXT,           -- human description; agent-owned
    topic_key   TEXT,           -- optional dimension key for upsert disambiguation; agent-owned
    scanner_ts  TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_features_workspace ON features(workspace);
CREATE INDEX IF NOT EXISTS idx_features_status ON features(status);
CREATE INDEX IF NOT EXISTS idx_features_topic_key ON features(topic_key);

-- ---------------------------------------------------------------------------
-- project_facets: the per-project stack fingerprint (M3/T8, AC-6).
--
-- Homogeneous rows + discriminator (the memory-type pattern, a stepping stone
-- toward a future graph): the languages, frameworks (with version), build
-- tools, and detected infrastructure/deployment/orchestration aspects the
-- scanners derive for a repo are persisted as facet rows here rather than as
-- ad-hoc columns on `projects`. `scope` is a generic, extensible vocabulary
-- (language, framework, build, infrastructure, deployment, orchestration,
-- ci_cd, ...) so a new aspect (e.g. documentation, data/ml) needs no schema
-- change -- only a new scope value. `key` is the detected name (e.g. "python",
-- "nestjs", "terraform") and `value` its detail/version (e.g. a framework
-- version, a manifest path, an IaC base path) or NULL when there is no detail.
--
-- 100% scanner-owned: there are no agent-owned columns here. Every `gaia scan`
-- run refreshes the fingerprint by upserting the current facets (keyed on
-- (workspace, project, scope, key), coalesce-safe) and pruning the stale ones
-- for the project -- a rescan REFRESHES without duplicating.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project_facets (
    workspace  TEXT NOT NULL,  -- FK -> workspaces.name
    project    TEXT NOT NULL,  -- FK -> projects.name within the same workspace
    scope      TEXT NOT NULL,  -- generic facet scope (language|framework|build|infrastructure|deployment|orchestration|ci_cd|...); scanner-owned
    key        TEXT NOT NULL,  -- detected name within the scope (e.g. 'python', 'nestjs', 'terraform'); scanner-owned
    value      TEXT,           -- detail/version for the facet (e.g. framework version, manifest path); scanner-owned
    scanner_ts TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, scope, key),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_project_facets_workspace ON project_facets(workspace);
CREATE INDEX IF NOT EXISTS idx_project_facets_scope ON project_facets(scope);

-- ---------------------------------------------------------------------------
-- tf_modules: Terraform module definitions tracked in the workspace
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tf_modules (
    workspace  TEXT NOT NULL,  -- FK -> workspaces.name
    project    TEXT NOT NULL,  -- FK -> projects.name within the same workspace
    name       TEXT NOT NULL,  -- module name; scanner-owned
    source     TEXT,           -- module source path or registry reference; scanner-owned
    version    TEXT,           -- pinned version; scanner-owned
    topic_key  TEXT,           -- optional dimension key for upsert disambiguation; scanner-owned
    scanner_ts TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_tf_modules_workspace ON tf_modules(workspace);
CREATE INDEX IF NOT EXISTS idx_tf_modules_topic_key ON tf_modules(topic_key);

-- ---------------------------------------------------------------------------
-- tf_live: live Terraform state (applied infrastructure resources)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tf_live (
    workspace  TEXT NOT NULL,   -- FK -> workspaces.name
    project    TEXT NOT NULL,   -- FK -> projects.name within the same workspace
    name       TEXT NOT NULL,   -- resource name; scanner-owned
    kind       TEXT,            -- resource type (e.g. 'aws_instance', 'google_sql_database_instance'); scanner-owned
    attributes TEXT,            -- JSON blob of selected attributes; scanner-owned
    scanner_ts TEXT,            -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_tf_live_workspace ON tf_live(workspace);

-- ---------------------------------------------------------------------------
-- releases: release/tag history
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS releases (
    workspace  TEXT NOT NULL,   -- FK -> workspaces.name
    project    TEXT NOT NULL,   -- FK -> projects.name within the same workspace
    name       TEXT NOT NULL,   -- release tag or version string; scanner-owned
    released_at TEXT,           -- ISO8601 release date; scanner-owned
    notes      TEXT,            -- release notes summary; agent-owned
    scanner_ts TEXT,            -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_releases_workspace ON releases(workspace);

-- ---------------------------------------------------------------------------
-- workloads: Kubernetes workloads / compute workloads tracked per project
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS workloads (
    workspace  TEXT NOT NULL,   -- FK -> workspaces.name
    project    TEXT NOT NULL,   -- FK -> projects.name within the same workspace
    name       TEXT NOT NULL,   -- workload name; scanner-owned
    kind       TEXT,            -- 'Deployment', 'StatefulSet', 'DaemonSet', 'Job', etc.; scanner-owned
    namespace  TEXT,            -- Kubernetes namespace; scanner-owned
    cluster    TEXT,            -- cluster name this runs on; scanner-owned
    scanner_ts TEXT,            -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_workloads_workspace ON workloads(workspace);
CREATE INDEX IF NOT EXISTS idx_workloads_cluster ON workloads(cluster);

-- ---------------------------------------------------------------------------
-- clusters_defined: cluster definitions declared in the codebase (Terraform, Helm, etc.)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS clusters_defined (
    workspace  TEXT NOT NULL,   -- FK -> workspaces.name
    project    TEXT NOT NULL,   -- FK -> projects.name within the same workspace
    name       TEXT NOT NULL,   -- cluster name; scanner-owned
    provider   TEXT,            -- 'gke', 'eks', 'aks', etc.; scanner-owned
    region     TEXT,            -- cloud region; scanner-owned
    scanner_ts TEXT,            -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, project, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (workspace, project) REFERENCES projects(workspace, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_clusters_defined_workspace ON clusters_defined(workspace);

-- ---------------------------------------------------------------------------
-- clusters: live cluster instances (workspace-level, not project-scoped)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS clusters (
    workspace  TEXT NOT NULL,   -- FK -> workspaces.name
    name       TEXT NOT NULL,   -- cluster name; scanner-owned
    provider   TEXT,            -- 'gke', 'eks', 'aks'; scanner-owned
    region     TEXT,            -- cloud region; scanner-owned
    attributes TEXT,            -- JSON blob for flexible extra attributes; agent-owned
    scanner_ts TEXT,            -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_clusters_workspace ON clusters(workspace);

-- ---------------------------------------------------------------------------
-- integrations: third-party integrations and tools installed in the workspace
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS integrations (
    workspace    TEXT NOT NULL,  -- FK -> workspaces.name
    name         TEXT NOT NULL,  -- integration name; scanner-owned
    kind         TEXT,           -- 'monitoring', 'alerting', 'security', 'network'; agent-owned
    version      TEXT,           -- installed version; scanner-owned
    install_path TEXT,           -- file path where the integration config lives; scanner-owned
    topic_key    TEXT,           -- optional dimension key for upsert disambiguation; scanner-owned
    scanner_ts   TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_integrations_workspace ON integrations(workspace);
CREATE INDEX IF NOT EXISTS idx_integrations_topic_key ON integrations(topic_key);

-- ---------------------------------------------------------------------------
-- gaia_installations: Gaia CLI installation records per machine
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS gaia_installations (
    workspace    TEXT NOT NULL,  -- FK -> workspaces.name
    machine      TEXT NOT NULL,  -- machine name or tailscale hostname; scanner-owned
    version      TEXT,           -- installed Gaia version; scanner-owned
    install_mode TEXT,           -- 'npm-global', 'local', 'dev'; scanner-owned
    scanner_ts   TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, machine),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_gaia_installations_workspace ON gaia_installations(workspace);

-- ---------------------------------------------------------------------------
-- machines: machines participating in this workspace (Tailscale network, etc.)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS machines (
    workspace    TEXT NOT NULL,  -- FK -> workspaces.name
    name         TEXT NOT NULL,  -- machine hostname; scanner-owned
    os           TEXT,           -- 'windows', 'linux', 'macos'; scanner-owned
    arch         TEXT,           -- 'amd64', 'arm64'; scanner-owned
    tailscale_ip TEXT,           -- Tailscale MagicDNS or IP; scanner-owned
    scanner_ts   TEXT,           -- ISO8601 timestamp of last scan; scanner-owned
    PRIMARY KEY (workspace, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_machines_workspace ON machines(workspace);

-- ---------------------------------------------------------------------------
-- agent_permissions: per-table per-agent write authorization
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agent_permissions (
    table_name  TEXT NOT NULL,   -- name of the target table
    agent_name  TEXT NOT NULL,   -- agent identifier (e.g. 'developer', 'platform-architect')
    allow_write INTEGER NOT NULL DEFAULT 0,  -- 1 = allow, 0 = deny (BOOLEAN)
    PRIMARY KEY (table_name, agent_name)
);

-- Example row for tests (1 row for developer->apps=allow)
INSERT OR IGNORE INTO agent_permissions (table_name, agent_name, allow_write)
VALUES ('apps', 'developer', 1);

-- ---------------------------------------------------------------------------
-- FTS5 mirror tables for full-text search (projects, apps, services)
-- ---------------------------------------------------------------------------

CREATE VIRTUAL TABLE IF NOT EXISTS projects_fts USING fts5(
    name,
    role,
    primary_language,
    content='projects',
    content_rowid='rowid'
);

CREATE VIRTUAL TABLE IF NOT EXISTS apps_fts USING fts5(
    name,
    description,
    topic_key,
    content='apps',
    content_rowid='rowid'
);

CREATE VIRTUAL TABLE IF NOT EXISTS services_fts USING fts5(
    name,
    description,
    topic_key,
    content='services',
    content_rowid='rowid'
);

-- Triggers to keep FTS5 mirrors in sync with base tables

CREATE TRIGGER IF NOT EXISTS projects_fts_insert AFTER INSERT ON projects BEGIN
    INSERT INTO projects_fts(rowid, name, role, primary_language)
    VALUES (new.rowid, new.name, new.role, new.primary_language);
END;

CREATE TRIGGER IF NOT EXISTS projects_fts_delete AFTER DELETE ON projects BEGIN
    INSERT INTO projects_fts(projects_fts, rowid, name, role, primary_language)
    VALUES ('delete', old.rowid, old.name, old.role, old.primary_language);
END;

CREATE TRIGGER IF NOT EXISTS projects_fts_update AFTER UPDATE ON projects BEGIN
    INSERT INTO projects_fts(projects_fts, rowid, name, role, primary_language)
    VALUES ('delete', old.rowid, old.name, old.role, old.primary_language);
    INSERT INTO projects_fts(rowid, name, role, primary_language)
    VALUES (new.rowid, new.name, new.role, new.primary_language);
END;

CREATE TRIGGER IF NOT EXISTS apps_fts_insert AFTER INSERT ON apps BEGIN
    INSERT INTO apps_fts(rowid, name, description, topic_key)
    VALUES (new.rowid, new.name, new.description, new.topic_key);
END;

CREATE TRIGGER IF NOT EXISTS apps_fts_delete AFTER DELETE ON apps BEGIN
    INSERT INTO apps_fts(apps_fts, rowid, name, description, topic_key)
    VALUES ('delete', old.rowid, old.name, old.description, old.topic_key);
END;

CREATE TRIGGER IF NOT EXISTS apps_fts_update AFTER UPDATE ON apps BEGIN
    INSERT INTO apps_fts(apps_fts, rowid, name, description, topic_key)
    VALUES ('delete', old.rowid, old.name, old.description, old.topic_key);
    INSERT INTO apps_fts(rowid, name, description, topic_key)
    VALUES (new.rowid, new.name, new.description, new.topic_key);
END;

CREATE TRIGGER IF NOT EXISTS services_fts_insert AFTER INSERT ON services BEGIN
    INSERT INTO services_fts(rowid, name, description, topic_key)
    VALUES (new.rowid, new.name, new.description, new.topic_key);
END;

CREATE TRIGGER IF NOT EXISTS services_fts_delete AFTER DELETE ON services BEGIN
    INSERT INTO services_fts(services_fts, rowid, name, description, topic_key)
    VALUES ('delete', old.rowid, old.name, old.description, old.topic_key);
END;

CREATE TRIGGER IF NOT EXISTS services_fts_update AFTER UPDATE ON services BEGIN
    INSERT INTO services_fts(services_fts, rowid, name, description, topic_key)
    VALUES ('delete', old.rowid, old.name, old.description, old.topic_key);
    INSERT INTO services_fts(rowid, name, description, topic_key)
    VALUES (new.rowid, new.name, new.description, new.topic_key);
END;

-- ---------------------------------------------------------------------------
-- B8: briefs / plans / dependencies -- project management tables
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS briefs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace    TEXT NOT NULL,        -- FK -> workspaces.name
    name         TEXT NOT NULL,        -- unique bare name within workspace (e.g. 'paths-and-identity-foundations')
    status       TEXT NOT NULL DEFAULT 'draft'
                 CHECK (status IN ('draft', 'open', 'in-progress', 'closed', 'archived')),
    surface_type TEXT,                 -- 'cli', 'api', 'infra', etc. (from frontmatter)
    title        TEXT,                 -- human title (# heading)
    objective    TEXT,                 -- ## Objective section
    context      TEXT,                 -- ## Context section
    approach     TEXT,                 -- ## Approach section
    out_of_scope TEXT,                 -- ## Out of Scope section
    topic_key    TEXT,                 -- optional dimension key
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    project      TEXT,                 -- project_identity of the project the brief was created for; moves with it (`gaia project move`); NULL = workspace-level brief; v65
    UNIQUE (workspace, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_briefs_workspace ON briefs(workspace);
CREATE INDEX IF NOT EXISTS idx_briefs_status ON briefs(status);
CREATE INDEX IF NOT EXISTS idx_briefs_topic_key ON briefs(topic_key);

CREATE TABLE IF NOT EXISTS acceptance_criteria (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    brief_id       INTEGER NOT NULL,
    ac_id          TEXT NOT NULL,
    description    TEXT,
    evidence_type  TEXT,
    evidence_shape TEXT,
    artifact_path  TEXT,
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'done', 'blocked', 'descoped')),
    FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE
);
-- 'descoped' (v21) is a HARD-TERMINAL status: an AC deliberately removed from
-- scope. Unlike a task's reopenable 'skipped', there is NO transition OUT of
-- 'descoped' (see gaia.state.transitions.AC_LIFECYCLE_TRANSITIONS). It is part
-- of the TERMINAL set {done, descoped} that verify_brief treats as resolved.

CREATE INDEX IF NOT EXISTS idx_acceptance_criteria_brief ON acceptance_criteria(brief_id);

CREATE TABLE IF NOT EXISTS milestones (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    brief_id    INTEGER NOT NULL,
    order_num   INTEGER NOT NULL,
    name        TEXT NOT NULL,
    description TEXT,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done', 'blocked')),
    FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_milestones_brief ON milestones(brief_id);

CREATE TABLE IF NOT EXISTS brief_dependencies (
    brief_id          INTEGER NOT NULL,
    depends_on_id     INTEGER NOT NULL,
    PRIMARY KEY (brief_id, depends_on_id),
    FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE,
    FOREIGN KEY (depends_on_id) REFERENCES briefs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS plans (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    brief_id   INTEGER NOT NULL UNIQUE,
    status     TEXT NOT NULL DEFAULT 'draft'
               CHECK (status IN ('draft', 'active', 'closed')),
    content    TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    -- v57: a paused plan stays 'active' (approved) but its tasks are not
    -- dispatched; the pause always carries its reason.
    paused_at    TEXT,
    pause_reason TEXT,
    FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE
);

-- v57: every replaced version of a plan, with why it was replaced. The current
-- version is plans.content; its number is one past the highest kept here.
CREATE TABLE IF NOT EXISTS plan_versions (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id   INTEGER NOT NULL,
    version   INTEGER NOT NULL,
    status    TEXT,
    content   TEXT,
    reason    TEXT,
    change_id INTEGER REFERENCES plan_changes(id) ON DELETE SET NULL,
    saved_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (plan_id, version),
    FOREIGN KEY (plan_id) REFERENCES plans(id) ON DELETE CASCADE
);

-- v57: a managed plan change. The orchestrator requests it with a
-- justification, the planner proposes which tasks it affects and why, the
-- orchestrator approves, the planner applies it as a new plan version.
CREATE TABLE IF NOT EXISTS plan_changes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id       INTEGER NOT NULL,
    justification TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'requested'
                  CHECK (status IN ('requested', 'proposed', 'approved', 'applied')),
    proposal      TEXT,
    requested_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    proposed_at   TEXT,
    approved_at   TEXT,
    applied_at    TEXT,
    withdrawn_at     TEXT,  -- v76: set when an open change is withdrawn; status keeps the state it was withdrawn from
    withdrawn_reason TEXT,  -- v76: why it was withdrawn
    signed_failed_gates TEXT,  -- v80: comma-separated failed gates the approve was signed over (--rewrites-failed-gate); NULL = approved over none. apply refuses any other failed gate it reaches.
    FOREIGN KEY (plan_id) REFERENCES plans(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS plan_change_tasks (
    change_id INTEGER NOT NULL,
    task_id   INTEGER NOT NULL,
    reason    TEXT NOT NULL,
    PRIMARY KEY (change_id, task_id),
    FOREIGN KEY (change_id) REFERENCES plan_changes(id) ON DELETE CASCADE,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

-- v76: the gates a change names for an affected task; apply stales only
-- those on that task, and every gate of an affected task that has none here.
CREATE TABLE IF NOT EXISTS plan_change_gates (
    change_id INTEGER NOT NULL,
    gate_id   INTEGER NOT NULL,
    PRIMARY KEY (change_id, gate_id),
    FOREIGN KEY (change_id) REFERENCES plan_changes(id) ON DELETE CASCADE,
    FOREIGN KEY (gate_id) REFERENCES task_gates(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id       INTEGER NOT NULL,
    order_num     INTEGER NOT NULL,
    goal          TEXT,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'done', 'skipped')),
    evidence_path TEXT,
    -- Current-epoch provenance, intentionally not foreign keys: harness event
    -- retention must not erase whether an override still carries this status or
    -- whether its divergence was already recorded.
    close_override_event_id INTEGER,
    close_override_divergence_event_id INTEGER,
    FOREIGN KEY (plan_id) REFERENCES plans(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_tasks_plan ON tasks(plan_id);

-- ---------------------------------------------------------------------------
-- task_gates (v34): planner-authored typed verification gate slot
-- ---------------------------------------------------------------------------
-- One-to-many child of tasks (a task may carry several gates). This is the
-- persisted, queryable home for a planner-authored gate that today lives only
-- as markdown prose in plans.content. verification_type is a REAL column with
-- a CHECK against the four VALID_VERIFICATION_TYPES literals (gaia.state) --
-- registered in STATE_MACHINE_REGISTRY so the SQL CHECK and the Python tuple
-- are held identical by tools/state/diff_source_of_truth.py. The evidence
-- column NAMES (evidence_type / evidence_shape / artifact_path) are copied
-- VERBATIM from acceptance_criteria for cross-table consistency. `status` is
-- also a REAL column with a CHECK against the three VALID_GATE_STATUSES
-- literals (gaia.state) as of v36 -- registered in STATE_MACHINE_REGISTRY
-- alongside verification_type, closing the documented asymmetry where this
-- column previously had no matching DB CHECK (see v35_to_v36.sql for the
-- rebuild migration that added it). `status` carries membership-only
-- enforcement -- no transition-legality state machine, just pending/pass/fail
-- (gate lifecycle beyond that vocabulary is the verifier's concern, out of
-- scope for R1-A).
CREATE TABLE IF NOT EXISTS task_gates (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id           INTEGER NOT NULL,
    verification_type TEXT NOT NULL
                      CHECK (verification_type IN ('command', 'code', 'semantic', 'self_review')),
    evidence_type     TEXT,
    evidence_shape    TEXT,
    artifact_path     TEXT,
    status            TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'pass', 'fail')),
    stale_at          TEXT,            -- v56: set when the gate, its task goal or a covered AC changed after the verdict; the verdict itself is kept
    stale_reason      TEXT,            -- v56: what changed
    fail_cause        TEXT             -- v56: why a 'fail' failed; NULL for any other status
                      CHECK (fail_cause IN ('product', 'environment', 'broken_test', 'requirement_changed')),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_task_gates_task ON task_gates(task_id);

-- ---------------------------------------------------------------------------
-- task structure (v56): coverage and dependencies as rows, not goal prose
-- ---------------------------------------------------------------------------
-- The AC is keyed by its text id (AC-1), not acceptance_criteria.id:
-- upsert_brief deletes and re-inserts every AC row on each brief rewrite, so an
-- id foreign key would cascade the coverage away. A link to an AC that no longer
-- exists is reported by verify_brief.
CREATE TABLE IF NOT EXISTS task_acceptance_criteria (
    task_id INTEGER NOT NULL,
    ac_id   TEXT NOT NULL,
    PRIMARY KEY (task_id, ac_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id            INTEGER NOT NULL,
    depends_on_task_id INTEGER NOT NULL,
    PRIMARY KEY (task_id, depends_on_task_id),
    CHECK (task_id <> depends_on_task_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (depends_on_task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_task_acceptance_criteria_ac ON task_acceptance_criteria(ac_id);
CREATE INDEX IF NOT EXISTS idx_task_dependencies_on ON task_dependencies(depends_on_task_id);

-- ---------------------------------------------------------------------------
-- brief_decisions (v56): a decision replaces at most one earlier decision, and
-- is replaced at most once; current = not replaced by any row.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS brief_decisions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    brief_id      INTEGER NOT NULL,
    decision      TEXT NOT NULL,
    rationale     TEXT,
    supersedes_id INTEGER,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE,
    FOREIGN KEY (supersedes_id) REFERENCES brief_decisions(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_brief_decisions_brief ON brief_decisions(brief_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_brief_decisions_supersedes
    ON brief_decisions(supersedes_id) WHERE supersedes_id IS NOT NULL;

-- v58: the change history of a brief. Triggers write it, so every path that
-- edits an AC, adds a decision or replaces a plan version is recorded without
-- each writer having to remember to. source='reconstructed' marks rows the
-- v58 migration inferred from rows that already existed; AC edits made before
-- v58 left no trace in the database and are not reconstructed.
CREATE TABLE IF NOT EXISTS brief_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    brief_id    INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    subject     TEXT,
    before      TEXT,
    after       TEXT,
    source      TEXT NOT NULL DEFAULT 'recorded'
                CHECK (source IN ('recorded', 'reconstructed')),
    occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_brief_events_brief ON brief_events(brief_id, occurred_at);

CREATE TRIGGER IF NOT EXISTS brief_events_brief_created
AFTER INSERT ON briefs
BEGIN
    INSERT INTO brief_events (brief_id, kind, subject, after)
    VALUES (NEW.id, 'brief_created', NEW.name,
            json_object('title', NEW.title, 'status', NEW.status));
END;

CREATE TRIGGER IF NOT EXISTS brief_events_brief_edited
AFTER UPDATE OF title, objective, context, approach, out_of_scope, status ON briefs
WHEN OLD.title IS NOT NEW.title OR OLD.objective IS NOT NEW.objective
  OR OLD.context IS NOT NEW.context OR OLD.approach IS NOT NEW.approach
  OR OLD.out_of_scope IS NOT NEW.out_of_scope OR OLD.status IS NOT NEW.status
BEGIN
    INSERT INTO brief_events (brief_id, kind, subject, before, after)
    VALUES (NEW.id, 'brief_edited', NEW.name,
            json_object('title', OLD.title, 'objective', OLD.objective, 'context', OLD.context,
                        'approach', OLD.approach, 'out_of_scope', OLD.out_of_scope, 'status', OLD.status),
            json_object('title', NEW.title, 'objective', NEW.objective, 'context', NEW.context,
                        'approach', NEW.approach, 'out_of_scope', NEW.out_of_scope, 'status', NEW.status));
END;

CREATE TRIGGER IF NOT EXISTS brief_events_ac_added
AFTER INSERT ON acceptance_criteria
BEGIN
    INSERT INTO brief_events (brief_id, kind, subject, after)
    VALUES (NEW.brief_id, 'ac_added', NEW.ac_id,
            json_object('description', NEW.description, 'evidence_type', NEW.evidence_type,
                        'evidence_shape', NEW.evidence_shape, 'status', NEW.status));
    UPDATE briefs SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = NEW.brief_id;
END;

CREATE TRIGGER IF NOT EXISTS brief_events_ac_edited
AFTER UPDATE ON acceptance_criteria
WHEN OLD.description IS NOT NEW.description OR OLD.evidence_type IS NOT NEW.evidence_type
  OR OLD.evidence_shape IS NOT NEW.evidence_shape OR OLD.artifact_path IS NOT NEW.artifact_path
  OR OLD.status IS NOT NEW.status OR OLD.ac_id IS NOT NEW.ac_id
BEGIN
    INSERT INTO brief_events (brief_id, kind, subject, before, after)
    VALUES (NEW.brief_id, 'ac_edited', NEW.ac_id,
            json_object('description', OLD.description, 'evidence_type', OLD.evidence_type,
                        'evidence_shape', OLD.evidence_shape, 'artifact_path', OLD.artifact_path,
                        'status', OLD.status),
            json_object('description', NEW.description, 'evidence_type', NEW.evidence_type,
                        'evidence_shape', NEW.evidence_shape, 'artifact_path', NEW.artifact_path,
                        'status', NEW.status));
    UPDATE briefs SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = NEW.brief_id;
END;

-- The WHEN guard skips the cascade from deleting the brief itself: by then the
-- brief row is gone and the event would violate its own foreign key.
CREATE TRIGGER IF NOT EXISTS brief_events_ac_removed
AFTER DELETE ON acceptance_criteria
WHEN EXISTS (SELECT 1 FROM briefs WHERE id = OLD.brief_id)
BEGIN
    INSERT INTO brief_events (brief_id, kind, subject, before)
    VALUES (OLD.brief_id, 'ac_removed', OLD.ac_id,
            json_object('description', OLD.description, 'status', OLD.status));
    UPDATE briefs SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = OLD.brief_id;
END;

CREATE TRIGGER IF NOT EXISTS brief_events_decision_added
AFTER INSERT ON brief_decisions
BEGIN
    INSERT INTO brief_events (brief_id, kind, subject, after)
    VALUES (NEW.brief_id, 'decision_added', 'D' || NEW.id,
            json_object('decision', NEW.decision, 'rationale', NEW.rationale,
                        'supersedes_id', NEW.supersedes_id));
END;

CREATE TRIGGER IF NOT EXISTS brief_events_plan_version_replaced
AFTER INSERT ON plan_versions
BEGIN
    INSERT INTO brief_events (brief_id, kind, subject, after)
    SELECT p.brief_id, 'plan_version_replaced', 'plan ' || NEW.plan_id || ' v' || NEW.version,
           json_object('reason', NEW.reason, 'status', NEW.status, 'change_id', NEW.change_id,
                       'chars', length(NEW.content))
    FROM plans p WHERE p.id = NEW.plan_id;
END;

-- v58: token usage at the grain Claude Code bills it -- one row per API
-- message, keyed by (session_id, message_id). A transcript repeats a message's
-- usage on every content-block line and a resumed subagent's transcript is
-- re-read whole, so any per-line or per-stop sum double counts; the key makes
-- re-ingesting a transcript a no-op. Plan/brief/workspace binding is NOT
-- stamped here: it is resolved at read time through
-- agent_contract_handoffs.harness_agent_id, so a mis-stamped handoff row can
-- be corrected once instead of in every usage row. The main (orchestrator)
-- thread has harness_agent_id NULL and agent_type 'main'; a subagent's
-- agent_type is the agentType of its *.meta.json.
CREATE TABLE IF NOT EXISTS token_usage (
    session_id            TEXT NOT NULL,
    message_id            TEXT NOT NULL,
    harness_agent_id      TEXT,
    agent_type            TEXT NOT NULL,
    model                TEXT,
    timestamp             TEXT NOT NULL,
    input_tokens          INTEGER NOT NULL DEFAULT 0,
    output_tokens         INTEGER NOT NULL DEFAULT 0,
    cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens     INTEGER NOT NULL DEFAULT 0,
    transcript_path       TEXT NOT NULL,
    PRIMARY KEY (session_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_token_usage_agent ON token_usage(harness_agent_id) WHERE harness_agent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_token_usage_timestamp ON token_usage(timestamp);

-- ---------------------------------------------------------------------------
-- evidence (three-tier storage model)
-- ---------------------------------------------------------------------------
-- Per-AC evidence rows. Two storage modes:
--   inline: text IS NOT NULL, artifact_path IS NULL (payload <= 4096 bytes)
--   blob:   text IS NULL, artifact_path IS NOT NULL (payload stored in FS)
-- type CHECK enforces the evidence taxonomy. brief_id CASCADE cleans up rows.

CREATE TABLE IF NOT EXISTS evidence (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    brief_id         INTEGER NOT NULL,
    ac_id            TEXT NOT NULL,
    task_id          TEXT,
    type             TEXT NOT NULL CHECK (type IN ('text', 'file', 'command_output', 'url', 'screenshot')),
    text             TEXT,
    artifact_path    TEXT,
    size_bytes       INTEGER,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    created_by_agent TEXT,
    gate_id          INTEGER REFERENCES task_gates(id) ON DELETE SET NULL,  -- v56: the gate this evidence came from
    polarity         TEXT NOT NULL DEFAULT 'positive'                        -- v56: 'negative' records evidence that refutes
                     CHECK (polarity IN ('positive', 'negative')),
    FOREIGN KEY (brief_id) REFERENCES briefs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_evidence_brief ON evidence(brief_id);
CREATE INDEX IF NOT EXISTS idx_evidence_ac ON evidence(brief_id, ac_id);
CREATE INDEX IF NOT EXISTS idx_evidence_gate ON evidence(gate_id);

-- ---------------------------------------------------------------------------
-- FTS5 mirror for briefs (objective / context / approach)
-- ---------------------------------------------------------------------------

CREATE VIRTUAL TABLE IF NOT EXISTS briefs_fts USING fts5(
    objective,
    context,
    approach,
    content='briefs',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS briefs_ai AFTER INSERT ON briefs BEGIN
    INSERT INTO briefs_fts(rowid, objective, context, approach)
    VALUES (new.id, new.objective, new.context, new.approach);
END;

CREATE TRIGGER IF NOT EXISTS briefs_ad AFTER DELETE ON briefs BEGIN
    INSERT INTO briefs_fts(briefs_fts, rowid, objective, context, approach)
    VALUES ('delete', old.id, old.objective, old.context, old.approach);
END;

CREATE TRIGGER IF NOT EXISTS briefs_au AFTER UPDATE ON briefs BEGIN
    INSERT INTO briefs_fts(briefs_fts, rowid, objective, context, approach)
    VALUES ('delete', old.id, old.objective, old.context, old.approach);
    INSERT INTO briefs_fts(rowid, objective, context, approach)
    VALUES (new.id, new.objective, new.context, new.approach);
END;

-- ===========================================================================
-- === Local data migration tables (added 2026-05-05) ===
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- episodes: episodic memory entries (one row per agent turn / task outcome)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS episodes (
    episode_id            TEXT NOT NULL PRIMARY KEY,
    workspace             TEXT NOT NULL,              -- FK -> workspaces.name
    timestamp             TEXT NOT NULL,
    session_id            TEXT,
    task_id               TEXT,
    agent                 TEXT,
    type                  TEXT,
    title                 TEXT,
    prompt                TEXT,
    enriched_prompt       TEXT,
    wf_prompt             TEXT,
    clarifications        TEXT,
    keywords              TEXT,
    tags                  TEXT,
    commands_executed     TEXT,
    context_metrics       TEXT,
    relevance_score       REAL,
    outcome               TEXT,
    duration_seconds      REAL,
    exit_code             INTEGER,
    plan_status           TEXT,
    output_length         INTEGER,
    output_tokens_approx  INTEGER,
    tier                  TEXT,                         -- security tier (T0/T1/T2/T3); v10 addition
    -- v35: widened to include NEEDS_VERIFICATION (harness R2 -- verifier-role
    -- gated COMPLETE; mirrors the agent_contract_handoffs.task_status CHECK).
    CHECK (plan_status IS NULL OR plan_status IN ('IN_PROGRESS', 'APPROVAL_REQUEST', 'COMPLETE', 'BLOCKED', 'NEEDS_INPUT', 'NEEDS_VERIFICATION')),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_episodes_workspace_timestamp ON episodes(workspace, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_session ON episodes(session_id);
-- idx_episodes_tier and idx_episodes_tier_outcome are created by the migration on
-- existing DBs (v9_to_v10.sql) and by the fresh-install variant (v9_to_v10_fresh.sql)
-- on clean installs. They cannot be declared here because schema.sql runs before
-- migrations, and existing DBs do not yet have the tier column at that point.

CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
    episode_id UNINDEXED,
    prompt,
    enriched_prompt,
    tags,
    title,
    content='episodes',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS episodes_ai AFTER INSERT ON episodes BEGIN
    INSERT INTO episodes_fts(rowid, episode_id, prompt, enriched_prompt, tags, title)
    VALUES (new.rowid, new.episode_id, new.prompt, new.enriched_prompt, new.tags, new.title);
END;

CREATE TRIGGER IF NOT EXISTS episodes_ad AFTER DELETE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, episode_id, prompt, enriched_prompt, tags, title)
    VALUES ('delete', old.rowid, old.episode_id, old.prompt, old.enriched_prompt, old.tags, old.title);
END;

CREATE TRIGGER IF NOT EXISTS episodes_au AFTER UPDATE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, episode_id, prompt, enriched_prompt, tags, title)
    VALUES ('delete', old.rowid, old.episode_id, old.prompt, old.enriched_prompt, old.tags, old.title);
    INSERT INTO episodes_fts(rowid, episode_id, prompt, enriched_prompt, tags, title)
    VALUES (new.rowid, new.episode_id, new.prompt, new.enriched_prompt, new.tags, new.title);
END;

-- ---------------------------------------------------------------------------
-- episode_anomalies: structured anomaly records extracted from episodes
-- (v10 addition: episodic-workflow-to-db AC-3)
-- ---------------------------------------------------------------------------
-- Each row is one anomaly extracted from an episode's context_metrics blob.
-- Provides efficient type-filtered, time-windowed, and workspace-scoped
-- anomaly queries without full-table JSON parsing.
-- The payload column preserves the full original JSON for forward compat.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS episode_anomalies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id  TEXT NOT NULL,              -- FK -> episodes.episode_id
    workspace   TEXT NOT NULL,              -- denormalized for partition queries without JOIN
    timestamp   TEXT NOT NULL,              -- denormalized from parent episode for time-range queries
    type        TEXT NOT NULL,              -- e.g. "investigation_skip", "no_tool_use"
    severity    TEXT,                       -- e.g. "warning", "error", "info"
    message     TEXT,                       -- human-readable description
    payload     TEXT,                       -- full JSON object (forward-compat for extra keys)
    FOREIGN KEY (episode_id) REFERENCES episodes(episode_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_episode_anomalies_type      ON episode_anomalies(type);
CREATE INDEX IF NOT EXISTS idx_episode_anomalies_workspace  ON episode_anomalies(workspace, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_episode_anomalies_episode    ON episode_anomalies(episode_id);

-- ---------------------------------------------------------------------------
-- memory: curated memory documents (project_*, user_*, feedback_* markdown notes)
-- Note: name prefix "project_" is a memory category name, unrelated to projects table.
-- ---------------------------------------------------------------------------
--
-- Schema v4 (added 2026-05-22): two new nullable columns plus the memory_links
-- table for graph primitives.
-- Schema v11 (2026-05-26): memory.class promoted to NOT NULL with CHECK
--   constraint. All pre-v4 NULL rows were reclassified by task #2 before
--   the v10->v11 migration ran the table rebuild. Writer-side enforcement
--   remains but DDL now also enforces the invariant.
--
--   class   -- semantic role of the memory document. NOT NULL since v11.
--              Allowed values: 'anchor', 'thread', 'log'.
--   status  -- lifecycle marker for class=thread rows ({open,carry_forward,
--              graduated,closed}). NULL for class=anchor/log rows.
--
-- Schema v45 (added 2026-08-06): audience -- orthogonal to class/status/type.
--   audience -- which AGENT ROLE the row's content is FOR: 'orchestrator'
--               (routing/model-choice/report-style instructions, the
--               orchestrator-operator pair's own preferences), 'executor'
--               (preferences that apply to ANY dispatched specialist --
--               corroborate live, plain logging, intent-over-literal), or
--               'any' (unclassified / applies regardless -- the default, and
--               the value every pre-v45 row keeps). Kernel injection (wave 2,
--               out of scope here) will use this to select executor-only rows
--               for a subagent's kernel without leaking orchestrator-only
--               instructions. Never auto-tagged: the orchestrator classifies
--               a row's audience explicitly (a subagent cannot write curated
--               memory at all -- see _assert_dispatch_can_write_memory).
--
CREATE TABLE IF NOT EXISTS memory (
    workspace         TEXT NOT NULL,  -- FK -> workspaces.name
    name              TEXT NOT NULL,
    type              TEXT NOT NULL CHECK (type IN ('project', 'user', 'feedback', 'atom', 'decision', 'negative')),
    description       TEXT,
    body              TEXT NOT NULL,
    origin_session_id TEXT,
    updated_at        TEXT,
    class             TEXT NOT NULL DEFAULT 'log' CHECK (class IN ('anchor', 'thread', 'log')),  -- v4/v11
    status            TEXT,  -- v4: lifecycle for class=thread (open|carry_forward|graduated|closed)
    project_ref       TEXT,  -- remote-stable project anchor for project-scoped memory (projects.project_identity); NULL until populated. Column added v25 (scan-v2 SV1); populated/used in SV3.
    deleted_at        TEXT,  -- tombstone marker (scan-v2 SV3). NULL = live row; non-NULL ISO8601 = soft-deleted. delete_memory() sets this instead of DELETE so the row + body survive; hard DELETE is reserved for explicit human curation (delete_memory(hard=True)). All read paths filter `deleted_at IS NULL`. Column added v26.
    initiative        TEXT,  -- canonical project/initiative grouping key (clean, vantage-independent). Distinct from project_ref (the projects.project_identity anchor): initiative is the human-facing key that unifies git projects (basename of project_ref sans .git -> 'gaia', 'balance') AND logical initiatives that are NOT git repos ('branchkinect', 'buildwiz', 'axisio', ...). NULL when no initiative can be resolved without guessing. Populated at write time (upsert_memory / gaia memory add: --project -> basename(project_ref); --initiative -> normalized key). Column added v32; existing rows backfilled by scripts/migrations/v31_to_v32.sql.
    audience          TEXT CHECK (audience IN ('orchestrator', 'executor', 'any')) DEFAULT 'any',  -- v45: which agent role the row is for (see note above). Column added v45; existing rows default/backfill to 'any' (no behavior change on migration).
    injection_count    INTEGER NOT NULL DEFAULT 0,  -- v48: times this row was rendered inside an automatic context-injection block (get-relevant digest/sections/types, subagent kernel). Written by a narrow, dedicated UPDATE -- never the upsert path, never updated_at (see note on trg_memory_history below: telemetry columns are deliberately outside its WHEN clause). Column added v48; existing rows default/backfill to 0, never NULL. CAVEAT FOR ANY CONSUMER: the prefix accumulated BEFORE v50 is suspect, not signal -- until the v50 split the dispatch kernel bumped this column on every subagent dispatch, mixing a fixed dispatch frequency into the same total as real context injection. The split was forward-only: nothing was subtracted, and no row marks where the mixed prefix ends.
    deliberate_count   INTEGER NOT NULL DEFAULT 0,  -- v48: times a caller that IDENTIFIED this row read it -- by slug (show, story) or by naming the initiative holding it (get-relevant --initiative). A filtered window over the table identifies nothing it returns and never counts, however much of each row it renders. Kept SEPARATE from injection_count on purpose: mixing the two would let a row already selected for injection reinforce itself every time it is shown, freezing the ranking. Column added v48; existing rows default/backfill to 0, never NULL. CAVEAT FOR ANY CONSUMER: v49_to_v50.sql zeroed this axis across the whole corpus and v50_to_v51.sql dropped the capture table that held the prior values, so no pre-v50 deliberate figure survives anywhere in this database. Counts start at that reset, which makes this axis span a shorter window than injection_count -- the two are not comparable as totals.
    last_injected_at   TEXT,  -- v48: ISO8601 timestamp of the most recent automatic injection; NULL = never injected. Column added v48.
    last_deliberate_at TEXT,  -- v48: ISO8601 timestamp of the most recent deliberate read; NULL = never deliberately read. Column added v48.
    created_at         TEXT,  -- v50: row age. Forward-only BY DECISION -- no backfill, here or ever. NULL means "age unknown", never "age zero"; a pre-v50 row has no knowable birth date and every substitute (now, updated_at) is a fabrication that would distort a recency-weighted ranking. Column added v50.
    kernel_count       INTEGER NOT NULL DEFAULT 0,  -- v50: third access axis, separate from injection_count for the same reason injection and deliberate were kept apart in v48 -- mixing signals of different natures freezes the ranking. Fires on every subagent dispatch over type=user AND audience=executor rows. Column added v50; existing rows default/backfill to 0, never NULL. CAVEAT FOR ANY CONSUMER: this axis holds no pre-v50 history -- kernel injections before the split were counted into injection_count and were not moved here, so a low value on an old row means "not measured yet", not "not injected".
    last_kernel_at     TEXT,  -- v50: ISO8601 timestamp of the most recent kernel injection; NULL = never injected into a kernel. Column added v50.
    measured_at        TEXT,  -- v67: ISO8601 date (or datetime) the fact in the row was measured. NULL = the row states no measurement, or predates v67 and its date is unknown; never backfilled. Column added v67.
    method             TEXT,  -- v67: how the fact was measured (command, query, sample). NULL as for measured_at. Column added v67.
    kind               TEXT,  -- v71: fact | preference | decision | lesson | pending | defect | tool (v72). Backfilled from the claim word, else the type's default (scripts/migrations/v70_to_v71.sql); which kinds an owner may hold is the matrix in trg_memory_placement_* below and gaia/store/memory_placement.py.
    owner_level        TEXT,  -- v71: user | workspace | group | project | gaia. NULL only on a legacy row with neither initiative nor project_ref, listed for hand placement. Precedence at read time: gaia < user < workspace < group < project.
    until              TEXT,  -- v71: a preference's expiry -- an ISO date, or memory:<ws>/<slug> (holds while that row is live). NULL = standing.
    binary             TEXT,  -- v72: a tool's executable on PATH; the writer verifies it resolves. One live tool row per (workspace, binary).
    replaces           TEXT,  -- v72: the CLI the hooks judge a tool as (hooks/modules/security/cli_aliases.py); only a CLI the classifier models.
    effect             TEXT,  -- v74: read | local | runs-project-code, kind=tool only; written only by the signed `gaia memory declare` (gaia/store/declarations.py).
    surface            TEXT,  -- v75: conversation | sent | document, kind=preference only: the human-register surface the preference sets the form of. NULL = none named.
    backing            TEXT,  -- v79: what concluded a decision -- a commit, an artifact, a fact row, a contract conclusion. NULL = none named, or written before v79; never backfilled.
    PRIMARY KEY (workspace, name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memory_workspace ON memory(workspace);
CREATE INDEX IF NOT EXISTS idx_memory_type ON memory(type);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_tool_binary
    ON memory(workspace, binary) WHERE binary IS NOT NULL AND deleted_at IS NULL;
-- Note: idx_memory_class_status is NOT declared here. It is created by
-- scripts/migrations/v3_to_v4.sql after the columns exist on the live DB.
-- Declaring it here would parse-fail on v3 DBs during the schema.sql replay
-- because the index references columns that schema.sql declares but
-- `CREATE TABLE IF NOT EXISTS` does not add to pre-existing tables.

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    workspace UNINDEXED,
    name UNINDEXED,
    description,
    body,
    content='memory',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS memory_ai AFTER INSERT ON memory BEGIN
    INSERT INTO memory_fts(rowid, workspace, name, description, body)
    VALUES (new.rowid, new.workspace, new.name, new.description, new.body);
END;

CREATE TRIGGER IF NOT EXISTS memory_ad AFTER DELETE ON memory BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, workspace, name, description, body)
    VALUES ('delete', old.rowid, old.workspace, old.name, old.description, old.body);
END;

-- v48: memory_au's WHEN clause scopes the re-index to the four columns the
-- INSERT statements below actually write into memory_fts (workspace, name,
-- description, body). Before this, the trigger had no WHEN clause and fired
-- on EVERY UPDATE -- including a future telemetry-only write that touches
-- only injection_count/deliberate_count/last_injected_at/last_deliberate_at.
-- Those columns carry no search content, so re-indexing on their account
-- amplified write-per-read for no benefit: any surface that reads a curated
-- row (gaia memory show, get-relevant --initiative) would have re-indexed
-- that row's full FTS document on every read. The WHEN clause makes such a
-- write a no-op for this trigger while a real name/description/body/
-- workspace change still re-indexes exactly as before.
CREATE TRIGGER IF NOT EXISTS memory_au AFTER UPDATE ON memory
WHEN OLD.workspace IS NOT NEW.workspace
   OR OLD.name IS NOT NEW.name
   OR OLD.description IS NOT NEW.description
   OR OLD.body IS NOT NEW.body
BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, workspace, name, description, body)
    VALUES ('delete', old.rowid, old.workspace, old.name, old.description, old.body);
    INSERT INTO memory_fts(rowid, workspace, name, description, body)
    VALUES (new.rowid, new.workspace, new.name, new.description, new.body);
END;

-- v71: the kind-per-owner matrix, judged on insert and on a placement change
-- only, so a telemetry update never fires it and a legacy row the matrix
-- forbids stays readable until it is curated. The messages are the ones
-- gaia/store/memory_placement.py::placement_refusal teaches.
CREATE TRIGGER IF NOT EXISTS trg_memory_placement_insert
BEFORE INSERT ON memory
WHEN NEW.kind IS NOT NULL OR NEW.owner_level IS NOT NULL OR NEW.until IS NOT NULL
   OR NEW.binary IS NOT NULL OR NEW.replaces IS NOT NULL
BEGIN
    SELECT CASE
        WHEN NEW.kind NOT IN ('fact', 'preference', 'decision', 'lesson', 'pending', 'defect', 'tool')
            THEN RAISE(ABORT, 'memory kind must be fact, preference, decision, lesson, pending, defect or tool')
        WHEN NEW.owner_level NOT IN ('user', 'workspace', 'group', 'project', 'gaia')
            THEN RAISE(ABORT, 'memory owner_level must be user, workspace, group, project or gaia')
        WHEN NEW.kind = 'tool' AND NEW.owner_level IS NOT 'user'
            THEN RAISE(ABORT, 'a tool belongs to the user (--type=user --kind=tool --binary=<name>): it is a program built for him, whichever project it serves')
        WHEN NEW.owner_level = 'user' AND NEW.kind NOT IN ('fact', 'preference', 'tool')
            THEN RAISE(ABORT, 'the user owns facts, preferences and tools only; a decision, lesson or pending belongs to a workspace, group or project, a defect to gaia')
        WHEN NEW.owner_level = 'workspace' AND NEW.kind NOT IN ('fact', 'preference', 'decision')
            THEN RAISE(ABORT, 'a workspace owns facts, preferences and decisions; a lesson or pending belongs to a group or project, a defect to gaia')
        WHEN NEW.owner_level IN ('group', 'project') AND NEW.kind = 'defect'
            THEN RAISE(ABORT, 'a defect is Gaia failing in use and belongs to gaia; a bug in the product is this project''s pending')
        WHEN NEW.owner_level = 'gaia' AND NEW.kind NOT IN ('lesson', 'defect')
            THEN RAISE(ABORT, 'gaia owns lessons and defects only; a fact, decision or pending about Gaia belongs to the gaia project')
        WHEN NEW.until IS NOT NULL AND NEW.kind IS NOT 'preference'
            THEN RAISE(ABORT, 'until belongs to a preference only: the date or the memory:<ws>/<slug> row while which it holds')
        WHEN NEW.kind = 'tool' AND NEW.binary IS NULL
            THEN RAISE(ABORT, 'a tool names its program: binary is required')
        WHEN NEW.kind IS NOT 'tool' AND (NEW.binary IS NOT NULL OR NEW.replaces IS NOT NULL)
            THEN RAISE(ABORT, 'binary and replaces belong to kind=tool only')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_memory_placement_update
BEFORE UPDATE OF kind, owner_level, until, binary, replaces ON memory
WHEN NEW.kind IS NOT NULL OR NEW.owner_level IS NOT NULL OR NEW.until IS NOT NULL
   OR NEW.binary IS NOT NULL OR NEW.replaces IS NOT NULL
BEGIN
    SELECT CASE
        WHEN NEW.kind NOT IN ('fact', 'preference', 'decision', 'lesson', 'pending', 'defect', 'tool')
            THEN RAISE(ABORT, 'memory kind must be fact, preference, decision, lesson, pending, defect or tool')
        WHEN NEW.owner_level NOT IN ('user', 'workspace', 'group', 'project', 'gaia')
            THEN RAISE(ABORT, 'memory owner_level must be user, workspace, group, project or gaia')
        WHEN NEW.kind = 'tool' AND NEW.owner_level IS NOT 'user'
            THEN RAISE(ABORT, 'a tool belongs to the user (--type=user --kind=tool --binary=<name>): it is a program built for him, whichever project it serves')
        WHEN NEW.owner_level = 'user' AND NEW.kind NOT IN ('fact', 'preference', 'tool')
            THEN RAISE(ABORT, 'the user owns facts, preferences and tools only; a decision, lesson or pending belongs to a workspace, group or project, a defect to gaia')
        WHEN NEW.owner_level = 'workspace' AND NEW.kind NOT IN ('fact', 'preference', 'decision')
            THEN RAISE(ABORT, 'a workspace owns facts, preferences and decisions; a lesson or pending belongs to a group or project, a defect to gaia')
        WHEN NEW.owner_level IN ('group', 'project') AND NEW.kind = 'defect'
            THEN RAISE(ABORT, 'a defect is Gaia failing in use and belongs to gaia; a bug in the product is this project''s pending')
        WHEN NEW.owner_level = 'gaia' AND NEW.kind NOT IN ('lesson', 'defect')
            THEN RAISE(ABORT, 'gaia owns lessons and defects only; a fact, decision or pending about Gaia belongs to the gaia project')
        WHEN NEW.until IS NOT NULL AND NEW.kind IS NOT 'preference'
            THEN RAISE(ABORT, 'until belongs to a preference only: the date or the memory:<ws>/<slug> row while which it holds')
        WHEN NEW.kind = 'tool' AND NEW.binary IS NULL
            THEN RAISE(ABORT, 'a tool names its program: binary is required')
        WHEN NEW.kind IS NOT 'tool' AND (NEW.binary IS NOT NULL OR NEW.replaces IS NOT NULL)
            THEN RAISE(ABORT, 'binary and replaces belong to kind=tool only')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_memory_effect_insert
BEFORE INSERT ON memory
WHEN NEW.effect IS NOT NULL
BEGIN
    SELECT CASE
        WHEN NEW.kind IS NOT 'tool'
            THEN RAISE(ABORT, 'effect belongs to kind=tool only')
        WHEN NEW.effect NOT IN ('read', 'local', 'runs-project-code')
            THEN RAISE(ABORT, 'a tool effect is read, local or runs-project-code')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_memory_effect_update
BEFORE UPDATE OF effect, kind ON memory
WHEN NEW.effect IS NOT NULL
BEGIN
    SELECT CASE
        WHEN NEW.kind IS NOT 'tool'
            THEN RAISE(ABORT, 'effect belongs to kind=tool only')
        WHEN NEW.effect NOT IN ('read', 'local', 'runs-project-code')
            THEN RAISE(ABORT, 'a tool effect is read, local or runs-project-code')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_memory_surface_insert
BEFORE INSERT ON memory
WHEN NEW.surface IS NOT NULL
BEGIN
    SELECT CASE
        WHEN NEW.kind IS NOT 'preference'
            THEN RAISE(ABORT, 'surface belongs to kind=preference only')
        WHEN NEW.surface NOT IN ('conversation', 'sent', 'document')
            THEN RAISE(ABORT, 'a preference surface is conversation, sent or document')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_memory_surface_update
BEFORE UPDATE OF surface, kind ON memory
WHEN NEW.surface IS NOT NULL
BEGIN
    SELECT CASE
        WHEN NEW.kind IS NOT 'preference'
            THEN RAISE(ABORT, 'surface belongs to kind=preference only')
        WHEN NEW.surface NOT IN ('conversation', 'sent', 'document')
            THEN RAISE(ABORT, 'a preference surface is conversation, sent or document')
    END;
END;

-- v74: an exact literal command form a project declares with an effect
-- (gaia/store/declarations.py), written only by the signed `gaia memory declare`.
-- v77: files holds the JSON seals of the script and its depth-1 files at declare time.
CREATE TABLE IF NOT EXISTS command_declarations (
    workspace   TEXT NOT NULL,
    project     TEXT NOT NULL,
    command     TEXT NOT NULL,
    effect      TEXT NOT NULL CHECK (effect IN ('read', 'local', 'runs-project-code')),
    declared_at TEXT NOT NULL,
    files       TEXT,
    PRIMARY KEY (workspace, project, command)
);

-- ---------------------------------------------------------------------------
-- memory_links (v4): graph primitives between curated memory rows.
-- kind enum enforced via CHECK because it is a fresh table -- no rebuild risk.
--   relates_to     -- general association
--   supersedes     -- src (the new row) replaces dst (the old row);
--                     injector excludes rows that are dst of an active
--                     supersedes edge
--   derived_from   -- src is a refinement / instance of dst
--   graduated_to   -- thread row graduated into an anchor row
-- `workspace` is the src row's; `dst_workspace` (v61) names the dst row's
-- when the edge crosses owners -- a user row in _gaia_user replacing one still
-- under a project workspace -- and is NULL when both ends share `workspace`.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS memory_links (
    workspace     TEXT NOT NULL,  -- FK -> workspaces.name
    src_name      TEXT NOT NULL,
    dst_name      TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('relates_to', 'supersedes', 'derived_from', 'graduated_to')),
    created_at    TEXT,
    dst_workspace TEXT,
    PRIMARY KEY (workspace, src_name, dst_name, kind),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS memory_links_src ON memory_links(workspace, src_name);
CREATE INDEX IF NOT EXISTS idx_memory_links_dst_kind ON memory_links(workspace, dst_name, kind);
CREATE INDEX IF NOT EXISTS idx_memory_links_dst_workspace
    ON memory_links(dst_workspace, dst_name, kind) WHERE dst_workspace IS NOT NULL;

-- ---------------------------------------------------------------------------
-- memory_history: provenance / version audit trail for `memory` rows
-- (scan-v2 SV3). trg_memory_history fires AFTER UPDATE on `memory` to capture
-- before/after of the columns that carry data or lineage -- the same pattern
-- as trg_pcc_history / trg_project_history above, applied to `memory`.
--
-- This single trigger blinds three memory-loss vectors at the SQL layer, so
-- no code path can bypass it:
--   * archive-on-upsert: upsert_memory()'s ON CONFLICT DO UPDATE fires this
--     trigger, so the PREVIOUS body is archived under before_body before it is
--     overwritten -- the body is never lost, every version is recoverable.
--   * tombstone-on-delete: delete_memory() soft-deletes by setting deleted_at;
--     that UPDATE lands a history row (before_deleted_at NULL -> after non-NULL).
--   * relocate origin trace: relocate_memory() re-keys workspace; the trigger
--     records before_workspace -> after_workspace, preserving the move origin.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS memory_history (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace          TEXT NOT NULL,  -- FK -> workspaces.name (current workspace at time of change)
    name               TEXT NOT NULL,  -- memory slug (current name at time of change)
    before_name        TEXT,
    after_name         TEXT,
    before_workspace   TEXT,
    after_workspace    TEXT,
    before_body        TEXT,
    after_body         TEXT,
    before_type        TEXT,
    after_type         TEXT,
    before_description TEXT,
    after_description  TEXT,
    before_status      TEXT,
    after_status       TEXT,
    before_class       TEXT,
    after_class        TEXT,
    before_project_ref TEXT,
    after_project_ref  TEXT,
    before_initiative  TEXT,
    after_initiative   TEXT,
    before_deleted_at  TEXT,
    after_deleted_at   TEXT,
    changed_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    changed_by_agent   TEXT,  -- optional: GAIA_DISPATCH_AGENT at write time (NULL when trigger-populated)
    -- v33: ON DELETE CASCADE -- prune_empty_workspaces() deletes the parent
    -- workspaces row under foreign_keys=ON; without CASCADE any residual
    -- audit-trail row here (e.g. from a memory row later hard-deleted) makes
    -- the DELETE fail on an FK violation and the whole prune transaction roll
    -- back. This is audit-trail collateral, not curated content -- it is
    -- meant to disappear with the workspace it describes.
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memory_history_workspace_name ON memory_history(workspace, name);

-- trg_memory_history: fires AFTER UPDATE on `memory` whenever body, workspace,
-- type, description, status, or deleted_at changes. Uses `IS NOT` (not `!=`)
-- so a transition to/from NULL (e.g. deleted_at NULL -> timestamp on tombstone,
-- or description cleared) is still detected -- SQL `!=` against NULL is NULL
-- (falsy) and would silently miss it. Runs independently of the memory_au
-- trigger (that one only re-indexes memory_fts and is unaffected by this
-- trigger's columns).
--
-- v48: injection_count/deliberate_count/last_injected_at/last_deliberate_at
-- are deliberately ABSENT from the WHEN clause below. A telemetry UPDATE runs
-- on every deliberate read and every automatic injection -- if it tripped
-- this trigger, memory_history would grow without bound on every session
-- start. The WHEN clause is the enforcement point: adding a telemetry column
-- to it would silently turn every read into an audited write.
CREATE TRIGGER IF NOT EXISTS trg_memory_history
AFTER UPDATE ON memory
WHEN OLD.name IS NOT NEW.name
   OR OLD.body IS NOT NEW.body
   OR OLD.workspace IS NOT NEW.workspace
   OR OLD.type IS NOT NEW.type
   OR OLD.description IS NOT NEW.description
   OR OLD.status IS NOT NEW.status
   OR OLD.class IS NOT NEW.class
   OR OLD.project_ref IS NOT NEW.project_ref
   OR OLD.initiative IS NOT NEW.initiative
   OR OLD.deleted_at IS NOT NEW.deleted_at
BEGIN
    INSERT INTO memory_history (
        workspace, name,
        before_name, after_name,
        before_workspace, after_workspace,
        before_body, after_body,
        before_type, after_type,
        before_description, after_description,
        before_status, after_status,
        before_class, after_class,
        before_project_ref, after_project_ref,
        before_initiative, after_initiative,
        before_deleted_at, after_deleted_at,
        changed_at
    ) VALUES (
        NEW.workspace, NEW.name,
        OLD.name, NEW.name,
        OLD.workspace, NEW.workspace,
        OLD.body, NEW.body,
        OLD.type, NEW.type,
        OLD.description, NEW.description,
        OLD.status, NEW.status,
        OLD.class, NEW.class,
        OLD.project_ref, NEW.project_ref,
        OLD.initiative, NEW.initiative,
        OLD.deleted_at, NEW.deleted_at,
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    );
END;

-- ---------------------------------------------------------------------------
-- signals (v68): one pointer row per curated change another session should
-- hear about, read through a per-session cursor kept outside the database
-- (gaia/signals.py). The triggers name the subject; the writing session is
-- stamped by a TEMP trigger each writer connection installs
-- (gaia/store/writer.py::_stamp_signals_with_session). The memory UPDATE
-- trigger's column list must exclude the telemetry counters, as
-- trg_memory_history's does, or every read would announce a change.
-- op = 'delete' means the row left the live set (v73): a tombstone, a hard
-- delete, a demotion to class=log, or a supersedes link naming it the old row.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS signals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    subject    TEXT NOT NULL,  -- 'user' | 'project:<initiative>' | 'workspace:<ws>' (v73)
    source     TEXT NOT NULL,  -- table the change landed in
    workspace  TEXT,
    ref        TEXT,           -- the changed row's key within source
    op         TEXT NOT NULL CHECK (op IN ('insert', 'update', 'delete')),
    session_id TEXT            -- writing host session; NULL = unattributed writer
);

CREATE TRIGGER IF NOT EXISTS trg_signals_memory_insert
AFTER INSERT ON memory
WHEN NEW.type = 'user' OR NEW.initiative IS NOT NULL OR NEW.owner_level = 'workspace'
BEGIN
    INSERT INTO signals (subject, source, workspace, ref, op)
    VALUES (
        CASE WHEN NEW.type = 'user' THEN 'user'
             WHEN NEW.initiative IS NOT NULL THEN 'project:' || NEW.initiative
             ELSE 'workspace:' || NEW.workspace END,
        'memory', NEW.workspace, NEW.name, 'insert'
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_signals_memory_update
AFTER UPDATE ON memory
WHEN (NEW.type = 'user' OR NEW.initiative IS NOT NULL OR NEW.owner_level = 'workspace'
      OR OLD.type = 'user' OR OLD.initiative IS NOT NULL OR OLD.owner_level = 'workspace')
 AND (OLD.name IS NOT NEW.name
   OR OLD.body IS NOT NEW.body
   OR OLD.type IS NOT NEW.type
   OR OLD.description IS NOT NEW.description
   OR OLD.status IS NOT NEW.status
   OR OLD.class IS NOT NEW.class
   OR OLD.project_ref IS NOT NEW.project_ref
   OR OLD.initiative IS NOT NEW.initiative
   OR OLD.deleted_at IS NOT NEW.deleted_at
   OR OLD.audience IS NOT NEW.audience
   OR OLD.measured_at IS NOT NEW.measured_at
   OR OLD.method IS NOT NEW.method)
BEGIN
    INSERT INTO signals (subject, source, workspace, ref, op)
    VALUES (
        CASE
            WHEN NEW.type = 'user' THEN 'user'
            WHEN NEW.initiative IS NOT NULL THEN 'project:' || NEW.initiative
            WHEN NEW.owner_level = 'workspace' THEN 'workspace:' || NEW.workspace
            WHEN OLD.type = 'user' THEN 'user'
            WHEN OLD.initiative IS NOT NULL THEN 'project:' || OLD.initiative
            ELSE 'workspace:' || OLD.workspace
        END,
        'memory', NEW.workspace, NEW.name,
        CASE WHEN OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL THEN 'delete'
             WHEN NEW.class = 'log' AND OLD.class IS NOT 'log' THEN 'delete'
             ELSE 'update' END
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_signals_memory_delete
AFTER DELETE ON memory
WHEN OLD.deleted_at IS NULL
 AND (OLD.type = 'user' OR OLD.initiative IS NOT NULL OR OLD.owner_level = 'workspace')
BEGIN
    INSERT INTO signals (subject, source, workspace, ref, op)
    VALUES (
        CASE WHEN OLD.type = 'user' THEN 'user'
             WHEN OLD.initiative IS NOT NULL THEN 'project:' || OLD.initiative
             ELSE 'workspace:' || OLD.workspace END,
        'memory', OLD.workspace, OLD.name, 'delete'
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_signals_memory_superseded
AFTER INSERT ON memory_links
WHEN NEW.kind = 'supersedes'
BEGIN
    INSERT INTO signals (subject, source, workspace, ref, op)
    SELECT CASE WHEN m.type = 'user' THEN 'user'
                WHEN m.initiative IS NOT NULL THEN 'project:' || m.initiative
                ELSE 'workspace:' || m.workspace END,
           'memory', m.workspace, m.name, 'delete'
    FROM memory m
    WHERE m.workspace = COALESCE(NEW.dst_workspace, NEW.workspace)
      AND m.name = NEW.dst_name
      AND m.deleted_at IS NULL
      AND (m.type = 'user' OR m.initiative IS NOT NULL OR m.owner_level = 'workspace');
END;

-- ---------------------------------------------------------------------------
-- project_context_contracts: project-context.json reconstructed as (workspace, contract) rows
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project_context_contracts (
    workspace     TEXT NOT NULL,  -- FK -> workspaces.name
    contract_name TEXT NOT NULL,
    payload       TEXT NOT NULL,
    metadata      TEXT,
    updated_at    TEXT,
    PRIMARY KEY (workspace, contract_name),
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_project_context_contracts_workspace ON project_context_contracts(workspace);

-- ---------------------------------------------------------------------------
-- agent_contract_permissions: per-contract per-agent read/write authorization
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agent_contract_permissions (
    agent_name    TEXT NOT NULL,
    contract_name TEXT NOT NULL,
    can_read      INTEGER NOT NULL DEFAULT 0,
    can_write     INTEGER NOT NULL DEFAULT 0,
    cloud_scope   TEXT,             -- NULL = all providers; 'gcp', 'aws', etc. for overlays
    PRIMARY KEY (agent_name, contract_name, cloud_scope)
);

CREATE INDEX IF NOT EXISTS idx_agent_contract_perms_agent ON agent_contract_permissions(agent_name);

-- ---------------------------------------------------------------------------
-- surface_routing: intent-to-agent routing table.
-- Source of truth is each agent's `routing:` frontmatter block; seeded at
-- install time by tools/scan/seed_surface_routing.py (mirror of
-- seed_contract_permissions.py). The matcher tools/context/surface_router.py
-- reads this table instead of the retired config/surface-routing.json.
-- One row per surface. The *_json columns hold JSON-encoded arrays.
-- contract_sections mirrors the surface's primary agent's
-- project_context_contracts.read (single source of truth); sub_surfaces is
-- NULL except where a surface splits by sub-surface owner (e.g. planning_specs
-- -> brief owned by the orchestrator via the brief-spec skill, plan owned by
-- gaia-planner).
-- keywords_json is DEPRECATED: the matcher scores surfaces from commands_json
-- and artifacts_json only. No agent frontmatter declares `keywords` anymore.
-- The column is kept (not dropped) for backward compatibility with any
-- un-migrated install; its DEFAULT '[]' means a routing block that omits
-- `keywords` seeds cleanly with no crash.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS surface_routing (
    surface                TEXT NOT NULL PRIMARY KEY,
    primary_agent          TEXT NOT NULL,
    adjacent_surfaces_json TEXT NOT NULL DEFAULT '[]',
    contract_sections_json TEXT NOT NULL DEFAULT '[]',
    required_checks_json   TEXT NOT NULL DEFAULT '[]',
    keywords_json          TEXT NOT NULL DEFAULT '[]',  -- deprecated; unused by the matcher
    commands_json          TEXT NOT NULL DEFAULT '[]',
    artifacts_json         TEXT NOT NULL DEFAULT '[]',
    sub_surfaces_json      TEXT
);

-- ---------------------------------------------------------------------------
-- harness_events: append-only mirror of events.jsonl
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS harness_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace TEXT,             -- workspace name; NULL for global events
    ts        TEXT NOT NULL,
    type      TEXT NOT NULL,
    source    TEXT,
    agent     TEXT,
    result    TEXT,
    severity  TEXT,
    payload   TEXT
);

CREATE INDEX IF NOT EXISTS idx_harness_events_workspace_ts ON harness_events(workspace, ts DESC);
CREATE INDEX IF NOT EXISTS idx_harness_events_type ON harness_events(type);

-- ---------------------------------------------------------------------------
-- task_notifications: what Gaia has to tell the user -- a report, a reminder or a routine.
-- ---------------------------------------------------------------------------
-- A report is what a task or agent left behind; it is open while `unread` = 1.
-- A reminder (once) or a routine (recurring) is open while `closed_at` IS NULL
-- and always keeps `unread` = 0, so code older than v62, which knows this table
-- only as an unread inbox, never counts, lists as unread or acknowledges one.
--
-- A row is DUE when it is open and `due_at` is NULL or not after now. That is
-- evaluated at read time, never by a waking process: reading writes nothing,
-- and `gaia notifications ack|snooze|cancel` are the only transitions. `ack`
-- closes a reminder for good and moves a routine's `due_at` to its first
-- occurrence after now, so missed occurrences collapse into one.
--
-- A NULL `workspace` is global: every workspace's scoped read includes it.
-- `due_at` is a UTC instant; `recurrence` is a routine's JSON calendar|interval
-- spec; `pointer_workspace` locates a memory or project pointer. The body is
-- generic, never PII. Not curated memory, so -- like harness_events -- it is
-- written without an agent_permissions gate.
CREATE TABLE IF NOT EXISTS task_notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace  TEXT,
    task_name  TEXT NOT NULL,
    headline   TEXT NOT NULL,
    body       TEXT,
    session_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    unread     INTEGER NOT NULL DEFAULT 1,
    acked_at   TEXT,
    kind       TEXT NOT NULL DEFAULT 'report'
               CHECK (kind IN ('report', 'reminder', 'routine')),
    due_at     TEXT,
    recurrence TEXT,
    pointer_kind TEXT CHECK (pointer_kind IN ('skill', 'memory', 'project')),
    pointer_ref  TEXT,
    pointer_workspace TEXT,
    closed_at  TEXT
);

CREATE INDEX IF NOT EXISTS idx_task_notifications_unread ON task_notifications(unread, created_at DESC);

-- ---------------------------------------------------------------------------
-- RETIRED (v63): scheduled_tasks, scheduled_task_machines, scheduled_task_state
-- and schedule_suspensions.
-- ---------------------------------------------------------------------------
-- `gaia schedule` and the scheduler that started the host unattended no longer
-- exist; recurring work is a routine notification (see task_notifications).
-- Nothing reads or writes these four tables any more. They stay, with their
-- rows, so the retirement loses nothing and older code keeps working against
-- them; a later breaking migration drops them. Migration v62 -> v63 turned each
-- enabled scheduled task into one routine. `schedule_spec` is the neutral JSON
-- {"kind":"calendar", minute/hour/day_of_month/month/day_of_week} or
-- {"kind":"interval","every_seconds":N} that v63 read.
CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace     TEXT,                      -- workspace name; NULL for global
    name          TEXT NOT NULL,             -- stable task name (unique per workspace)
    schedule_spec TEXT NOT NULL,             -- NEUTRAL schedule as JSON (calendar|interval)
    schedule_hint TEXT,                       -- human render of the schedule (derived)
    prompt_body   TEXT,                       -- canonical prompt content (portable)
    prompt_path   TEXT,                       -- machine-local file the prompt materializes to
    project_dir   TEXT,                       -- cwd for the wrapper (machine-local)
    wrapper_kind  TEXT DEFAULT 'headless-claude', -- which wrapper template to generate
    enabled       INTEGER NOT NULL DEFAULT 1, -- 1 = should be installed; 0 = disabled (BOOLEAN)
    machine_scope TEXT NOT NULL DEFAULT 'all', -- 'all' | 'named' (see scheduled_task_machines)
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (workspace, name)
);

CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_workspace ON scheduled_tasks(workspace, enabled);

-- Machine scoping (only populated when scheduled_tasks.machine_scope = 'named').
-- machine_name matches machines.name (= platform.node()); no hard FK to machines
-- because a task may target a machine the scanner has not indexed yet.
CREATE TABLE IF NOT EXISTS scheduled_task_machines (
    task_id      INTEGER NOT NULL,           -- FK -> scheduled_tasks.id
    machine_name TEXT NOT NULL,              -- target machine hostname (= platform.node())
    PRIMARY KEY (task_id, machine_name),
    FOREIGN KEY (task_id) REFERENCES scheduled_tasks(id) ON DELETE CASCADE
);

-- Per-machine MATERIALIZATION state. The crontab is local to each machine, so
-- whether a desired task is actually installed is tracked per (task, machine).
-- `gaia schedule sync` writes this on a successful install; `status` and the
-- SessionStart reconciliation block read it.
CREATE TABLE IF NOT EXISTS scheduled_task_state (
    task_id        INTEGER NOT NULL,         -- FK -> scheduled_tasks.id
    machine_name   TEXT NOT NULL,            -- machine this state is for (= platform.node())
    backend        TEXT,                     -- 'cron' | 'launchd' | 'schtasks'
    installed      INTEGER NOT NULL DEFAULT 0, -- 1 = materialized in the scheduler (BOOLEAN)
    last_synced_at TEXT,                      -- ISO8601 of the last successful sync
    PRIMARY KEY (task_id, machine_name),
    FOREIGN KEY (task_id) REFERENCES scheduled_tasks(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- schedule_suspensions: retired with the rest of the scheduler tables above.
-- ---------------------------------------------------------------------------
-- A NULL `task_id` was the workspace-wide switch, a non-NULL one a single task.
CREATE TABLE IF NOT EXISTS schedule_suspensions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace    TEXT,                      -- workspace the suspension covers; NULL for global
    task_id      INTEGER,                   -- FK -> scheduled_tasks.id; NULL = workspace-wide switch
    suspended_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    until        TEXT,                      -- ISO8601 UTC expiry; NULL = indefinite
    reason       TEXT,                      -- optional note: why it was suspended
    FOREIGN KEY (task_id) REFERENCES scheduled_tasks(id) ON DELETE CASCADE
);

-- At most one live suspension per scope. NULLs compare as distinct in a UNIQUE
-- index, so the workspace-wide row needs COALESCE to collapse a NULL workspace
-- onto one key, and the two scopes need separate partial indexes.
CREATE UNIQUE INDEX IF NOT EXISTS idx_schedule_suspensions_global
    ON schedule_suspensions(COALESCE(workspace, '')) WHERE task_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_schedule_suspensions_task
    ON schedule_suspensions(task_id) WHERE task_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- approval_grants: DB-backed store for command_set approval grants (v7 / M3)
-- Replaces the filesystem JSON store (.claude/cache/approvals/).
-- Per D5/D10: no TTL column (enforced at query time via created_at + 10 min);
-- byte-for-byte command match per command_set item; each item is single-use.
-- reservation_tool_use_id holds only the CURRENT reservation and is cleared on
-- settlement; reserved_tool_use_ids_json is the durable history a settled item
-- leaves behind, which is what makes each host tool call usable once per grant.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS approval_grants (
    approval_id          TEXT PRIMARY KEY,           -- nonce, e.g. 32-char hex
    agent_id             TEXT,                       -- agent that initiated the request
    session_id           TEXT,                       -- CLAUDE_SESSION_ID at grant time
    command_set_json     TEXT NOT NULL,              -- JSON array of {command, rationale}
    scope                TEXT NOT NULL DEFAULT 'COMMAND_SET',  -- grant scope type
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    expires_at           TEXT,                       -- ISO8601 or NULL (TTL enforced at query time)
    status               TEXT NOT NULL DEFAULT 'PENDING',  -- PENDING|CONSUMED|FAILED|REVOKED|EXPIRED
    consumed_indexes_json TEXT,                      -- JSON array of consumed command_set indexes
    consumed_at          TEXT,                       -- ISO8601 when all items consumed
    revoked_at           TEXT,                       -- ISO8601 when explicitly revoked
    multi_use            INTEGER NOT NULL DEFAULT 0, -- 1 = multi-use grant, 0 = single-use (BOOLEAN)
    confirmed            INTEGER NOT NULL DEFAULT 0, -- 1 = grant confirmed by user, 0 = pending (BOOLEAN)
    request_fingerprint  TEXT,
    next_index           INTEGER NOT NULL DEFAULT 0,
    reservation_index    INTEGER,
    reservation_session_id TEXT,
    reservation_tool_use_id TEXT,
    reserved_tool_use_ids_json TEXT,
    reservation_at       TEXT,
    failed_index         INTEGER,
    failure_reason       TEXT,
    source               TEXT NOT NULL DEFAULT 'legacy'
);

CREATE INDEX IF NOT EXISTS idx_approval_grants_agent   ON approval_grants(agent_id);
CREATE INDEX IF NOT EXISTS idx_approval_grants_session ON approval_grants(session_id);
CREATE INDEX IF NOT EXISTS idx_approval_grants_status  ON approval_grants(status);

-- ---------------------------------------------------------------------------
-- agent_contract_handoffs: persisted SubagentStop contract envelopes (v9/M4)
-- Each row captures one agent session's closing contract envelope.
-- brief_id is NULLABLE -- agents without a brief context still produce a row.
-- EXTENSION_POINT: state-machine-completion can query WHERE brief_id=N.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agent_contract_handoffs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    contract_id      TEXT,                        -- v28/T7: CLI-minted contract/draft id
                     -- (gaia.contract.drafts.mint_draft_id, "{agent_id}.{token}").
                     -- THE idempotency key: gaia.store.writer.finalize_agent_contract_handoff
                     -- INSERTs ... ON CONFLICT(contract_id) DO NOTHING, so the first writer
                     -- to commit for a given contract_id establishes the row and every
                     -- subsequent write for the SAME contract_id (a retried finalize, or
                     -- -- T9 -- a racing hook backstop) is a genuine no-op. NULLABLE: legacy
                     -- rows written before T7 (and any writer that does not carry a contract
                     -- id) have no value here and are exempt from the uniqueness constraint
                     -- (SQLite's UNIQUE index permits any number of NULLs).
    agent_id         TEXT NOT NULL,               -- "a" + 16+ hex; minted by
                                                 -- `gaia contract init`
    session_id       TEXT,                        -- CLAUDE_SESSION_ID at SubagentStop time
    workspace        TEXT NOT NULL,               -- FK -> workspaces.name
    brief_id         INTEGER,                     -- NULLABLE FK -> briefs.id; EXTENSION_POINT
    -- v37: born-at-dispatch binding section. These four coordinates are stamped
    -- when the row is born at dispatch time (plan 34 / brief 114). All NULLABLE:
    -- a turn with no plan/task binding (investigation, memory) and every legacy
    -- row simply carries NULLs; only referential integrity of a PRESENT binding
    -- is validated (kind has no CHECK -- plan 34 S3). NOTE the column is named
    -- plan_task_id, NOT task_id, ON PURPOSE: it references tasks.id (a plan
    -- task), and the bare name `task_id` already denotes the harness agent id in
    -- task_info["task_id"] (plan 34 A1/F6). brief_id above is the fifth
    -- coordinate and already existed.
    plan_task_id      INTEGER,                    -- NULLABLE FK -> tasks.id (the plan task this turn executes)
    plan_id           INTEGER,                    -- NULLABLE FK -> plans.id
    parent_handoff_id INTEGER,                    -- NULLABLE FK -> agent_contract_handoffs.id (e.g. a verifier turn -> its producer's row)
    kind              TEXT,                        -- dispatch label (task_execution/verifier/investigation/memory/...); pure tag, no CHECK
    agent_state      TEXT NOT NULL               -- resolved turn state from the contract envelope
                     -- v37: RENAMED from task_status. v22/v35 (as task_status):
                     -- the CHECK mirrored the episodes.plan_status enum (the
                     -- canonical plan_status values -- see agent-protocol
                     -- SKILL.md and handoff_persister.py, which writes
                     -- envelope["agent_status"]["plan_status"] verbatim here);
                     -- v35 had widened it to include NEEDS_VERIFICATION (harness
                     -- R2). v37 renames the column to agent_state and adds the
                     -- born-at-dispatch ROW state DISPATCHED (a row is born
                     -- DISPATCHED and converges to a terminal verdict on
                     -- finalize). DISPATCHED is a ROW state ONLY, never an
                     -- envelope plan_status value (plan 34 F9) -- episodes.plan_status
                     -- and the envelope enum do NOT gain it.
                     CHECK (agent_state IN ('IN_PROGRESS', 'APPROVAL_REQUEST', 'COMPLETE', 'BLOCKED', 'NEEDS_INPUT', 'NEEDS_VERIFICATION', 'DISPATCHED')),
    -- v39: STRUCTURAL cut marker. NULL means the turn closed cleanly under its
    -- own `gaia contract finalize`; any non-NULL value means it did not, and
    -- names which lane closed it (gaia.state.CUT_REASONS -- never_finalized /
    -- reaped / backstop_capture / salvaged_truncation). Before v39 that fact
    -- lived only INSIDE raw_handoff_json as `degraded`/`reaped`/`salvaged`,
    -- where no SQL predicate can reach it without parsing every row.
    --
    -- DEFAULT-MARKED, NOT DEFAULT-CLEAN: insert_dispatched_handoff stamps
    -- 'never_finalized' at BIRTH and only finalize_agent_contract_handoff
    -- called without a cut_reason clears it. A clean closure is therefore
    -- something a turn EARNS by finalizing, not something it inherits by
    -- disappearing -- which is what makes the hardest case detectable: a
    -- harness cut where SubagentStop never fires leaves the row untouched, and
    -- the birth stamp is still on it.
    --
    -- No column DEFAULT on purpose: finalize's INSERT path (a legacy turn with
    -- no born row) must land CLEAN, so the value is always passed explicitly by
    -- the writer rather than supplied by the table.
    --
    -- No CHECK, mirroring `kind` above: a migrated DB gets this column through
    -- ALTER TABLE ADD COLUMN, which carries no CHECK, so declaring one only
    -- here would make the fresh-install and migrated shapes disagree.
    cut_reason       TEXT,
    -- v40: the harness's OWN per-run agent id (`agentId` on the Task result,
    -- `agent_id` on SubagentStart/SubagentStop payloads) -- a DIFFERENT
    -- identifier space from the CLI-minted agent_id above, independent and
    -- indistinguishable by shape (both match ^a[0-9a-f]{16,}$). Stamped by
    -- SubagentStart (gaia.store.writer.stamp_harness_agent_id), the one point
    -- in the dispatch lifecycle where both identities coexist BEFORE the turn
    -- can be cut; SubagentStop cannot be the stamping seam because it never
    -- fires on a harness cut -- the very case this join exists to recover.
    -- NULLABLE: legacy rows, and any turn whose start never reached the
    -- stamping seam, carry NULL. No CHECK, mirroring `kind`/`cut_reason`
    -- (ALTER TABLE ADD COLUMN carries no CHECK on the migrated path).
    harness_agent_id TEXT,
    -- v43: dispatch correlation + kernel payload. All stamped by
    -- insert_dispatched_handoff at birth (from the PreToolUse:Task payload)
    -- except claimed_at, which claim_dispatch_row sets exactly once when a
    -- SubagentStart correlates itself to this row. All NULLABLE: legacy rows
    -- and any birth whose payload lacked a coordinate carry NULLs. No CHECKs,
    -- mirroring kind/cut_reason/harness_agent_id (ALTER TABLE ADD COLUMN on
    -- the migrated path carries no CHECK).
    dispatch_prompt_id   TEXT,                    -- host prompt_id of the dispatching PreToolUse event
    dispatch_tool_use_id TEXT,                    -- host tool_use_id of the Task tool call
    dispatch_description TEXT,                    -- Task tool `description` parameter
    dispatch_prompt      TEXT,                    -- Task tool `prompt` parameter (the turn's goal)
    claimed_at           TEXT,                    -- ISO8601; set once by claim_dispatch_row
    context_anchors      TEXT,                    -- JSON list of context anchors computed at dispatch
    kernel_sections      TEXT,                    -- JSON object {role, surface, can_read, can_write}
    -- v44: the project the dispatch ran from ("name (/abs/path)"), resolved at
    -- birth against the workspace's project_identity section and rendered into
    -- the kernel's `project:` field. NULLABLE: legacy rows, and any dispatch
    -- whose cwd matched no known project, carry NULL. No CHECK, mirroring the
    -- v43 columns above.
    dispatch_project     TEXT,
    -- v46: the CONTINUATION link. A turn is a contract, and a resumed turn does
    -- not reopen the contract it already closed -- it CONTINUES into a new one
    -- that names where it came from. This column holds that edge: the id of the
    -- CLOSED row this row continues. NULL on every ordinary row (a turn that was
    -- never resumed after closing), non-NULL only on a link minted by
    -- gaia.store.writer.open_contract_continuation.
    --
    -- WHY NOT parent_handoff_id, which is already here and empty everywhere.
    -- That column is the DISPATCH parentage edge ("a verifier turn -> its
    -- producer's row"): a relation between two DIFFERENT turns about the same
    -- work. A continuation is the opposite relation -- the SAME turn, still
    -- running, writing its next contract. Overloading one column with both would
    -- (a) leave a chain walk unable to tell a continuation edge from a verifier
    -- edge without a second discriminator, and (b) genuinely collide: a resumed
    -- VERIFIER turn needs to record both the producer row it verifies AND the
    -- link it continues from, and one column cannot hold two parents. So the
    -- continuation gets its own edge and parent_handoff_id keeps its meaning.
    --
    -- No FOREIGN KEY, deliberately, mirroring kind / cut_reason /
    -- harness_agent_id / the dispatch_* columns: this column reaches an existing
    -- DB through ALTER TABLE ADD COLUMN, which carries no constraint, so
    -- declaring one only here would make the fresh-install and migrated shapes
    -- disagree. It also keeps prune_handoffs (a flat DELETE over a date window)
    -- from failing when a window boundary falls between two links of one chain;
    -- a pruned parent simply ends the walk.
    continues_handoff_id INTEGER,
    -- v53: capture-before-recycle evidence for a worktree released by a turn
    -- that never had a brief/AC to attribute a diff to (every turn has THIS
    -- row; only a planned one also has a brief). JSON object {artifact_path,
    -- sha256, size_bytes, worktree_path, captured_at} written by
    -- gaia.store.writer.attach_worktree_capture_to_contract, read back by
    -- get_contract_worktree_capture. NULL on every row this never applies to.
    -- No CHECK / FK, mirroring continues_handoff_id and its neighbors above:
    -- ALTER TABLE ADD COLUMN on the migrated path carries no constraint.
    worktree_capture_json TEXT,
    raw_handoff_json TEXT NOT NULL,               -- full contract envelope serialized
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    -- v33: ON DELETE CASCADE on workspace -- see memory_history's v33 note
    -- above; same prune-vs-audit-trail rationale. brief_id is left untouched
    -- (out of scope for this fix; briefs are curated content, not audit debris).
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE,
    FOREIGN KEY (brief_id)  REFERENCES briefs(id),
    -- v37 born-at-dispatch binding FKs. No ON DELETE action: a handoff is an
    -- audit row that must survive the deletion of the plan/task it referenced
    -- (SET NULL would need a table rebuild anyway; leaving it RESTRICT-by-omission
    -- is harmless because migrations run with foreign_keys=OFF and the runtime
    -- never hard-deletes tasks/plans out from under a live handoff).
    FOREIGN KEY (plan_task_id)      REFERENCES tasks(id),
    FOREIGN KEY (plan_id)           REFERENCES plans(id),
    FOREIGN KEY (parent_handoff_id) REFERENCES agent_contract_handoffs(id)
);

CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_workspace ON agent_contract_handoffs(workspace);
CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_brief     ON agent_contract_handoffs(brief_id);
CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_session   ON agent_contract_handoffs(session_id);
-- v28/T7: UNIQUE (not just an index) is what makes ON CONFLICT(contract_id) a
-- real constraint-backed idempotent UPSERT rather than an application-level
-- convention -- see the contract_id column comment above.
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_contract_handoffs_contract_id ON agent_contract_handoffs(contract_id);
-- SQLite does not index a foreign-key CHILD column automatically, so every
-- lookup of "which turns were dispatched for this task" scans the whole table.
-- That is the access path behind the task closure condition, which asks once
-- per gate write and grows with the contract history, not with the task.
CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_plan_task ON agent_contract_handoffs(plan_task_id);
-- v39: PARTIAL index over the cut population only. Cut rows are the minority
-- the query "which turns did not close cleanly" wants, and indexing only the
-- non-NULL side keeps the index proportional to that minority instead of to the
-- whole contract history.
CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_cut ON agent_contract_handoffs(cut_reason) WHERE cut_reason IS NOT NULL;
-- v40: PARTIAL index over the stamped population only -- the lookup this
-- serves is "recover the contract row for the harness agentId the parent
-- holds", which only ever targets non-NULL values.
CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_harness ON agent_contract_handoffs(harness_agent_id) WHERE harness_agent_id IS NOT NULL;
-- v43: PARTIAL index over the unclaimed side only -- claim_dispatch_row's
-- candidate query targets rows that are still DISPATCHED and unclaimed, a
-- transient minority of the contract history.
CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_unclaimed ON agent_contract_handoffs(dispatch_prompt_id) WHERE claimed_at IS NULL;
-- v46: PARTIAL index over the continuation links only. The access path it
-- serves is the forward walk "which row continues THIS one", asked once per
-- contract write on a closed row and once per SubagentStop chain collapse;
-- links are a small minority of the history, so the index tracks them, not it.
CREATE INDEX IF NOT EXISTS idx_agent_contract_handoffs_continues ON agent_contract_handoffs(continues_handoff_id) WHERE continues_handoff_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- agent_contract_handoff_approvals: approval decisions linked to handoffs (v9/M4)
-- CASCADE-deletes when the parent handoff row is removed.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS agent_contract_handoff_approvals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    handoff_id  INTEGER NOT NULL,                -- FK -> agent_contract_handoffs.id
    approval_id TEXT NOT NULL,                   -- FK -> approval_grants.approval_id
    decision    TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED', 'EXPIRED', 'REVOKED')),
    decided_at  TEXT NOT NULL,
    FOREIGN KEY (handoff_id)  REFERENCES agent_contract_handoffs(id) ON DELETE CASCADE,
    FOREIGN KEY (approval_id) REFERENCES approval_grants(approval_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_contract_handoff_approvals_handoff ON agent_contract_handoff_approvals(handoff_id);

-- ---------------------------------------------------------------------------
-- project_context_contracts_history: audit trail for PCC mutations (v9/M4)
-- trg_pcc_history fires AFTER UPDATE on project_context_contracts to capture
-- before/after payloads at the SQL layer.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project_context_contracts_history (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    contract_key        TEXT NOT NULL,            -- stores project_context_contracts.contract_name value
    workspace           TEXT NOT NULL,            -- FK -> workspaces.name
    before_payload_json TEXT,                     -- NULL on first insert (no prior value)
    after_payload_json  TEXT NOT NULL,            -- new payload value
    changed_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    changed_by_agent    TEXT,                     -- optional: GAIA_DISPATCH_AGENT at write time
    -- v33: ON DELETE CASCADE -- see memory_history's v33 note above; same
    -- prune-vs-audit-trail rationale.
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_pcc_history_contract ON project_context_contracts_history(contract_key);

-- trg_pcc_history: fires AFTER UPDATE on project_context_contracts to capture
-- before/after payloads at the SQL layer.
-- Fixed in v11: OLD.contract_key -> OLD.contract_name (PCC PK column name),
--               OLD/NEW.payload_json -> OLD/NEW.payload (PCC payload column name).
CREATE TRIGGER IF NOT EXISTS trg_pcc_history
AFTER UPDATE ON project_context_contracts
BEGIN
    INSERT INTO project_context_contracts_history (
        contract_key, workspace, before_payload_json, after_payload_json, changed_at
    ) VALUES (
        OLD.contract_name,
        OLD.workspace,
        OLD.payload,
        NEW.payload,
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    );
END;

-- ---------------------------------------------------------------------------
-- project_context: context sections keyed by the project they describe (v69).
-- Replaces project_context_contracts, which readers keep as a per-section
-- fallback until its rows are moved; history is written by the writer
-- (gaia/store/project_context.py::write_section), inserts included.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project_context (
    project_identity TEXT NOT NULL,
    contract_name    TEXT NOT NULL,
    payload          TEXT NOT NULL,
    metadata         TEXT,
    updated_at       TEXT,
    PRIMARY KEY (project_identity, contract_name)
);

CREATE TABLE IF NOT EXISTS project_context_history (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    project_identity    TEXT NOT NULL,
    contract_name       TEXT NOT NULL,
    before_payload_json TEXT,
    after_payload_json  TEXT NOT NULL,
    changed_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    changed_by_agent    TEXT,
    proposed_by         TEXT
);

CREATE INDEX IF NOT EXISTS idx_project_context_history_section
    ON project_context_history(project_identity, contract_name);

-- ---------------------------------------------------------------------------
-- proposals: what a closed turn proposed for the orchestrator to decide (v70).
-- One row per memory_delta proposal or update_contracts entry, recorded by
-- every close lane (gaia/store/proposals.py::record_proposals); the decision
-- stays here, joined to the proposing row through handoff_id.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS proposals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    handoff_id    INTEGER NOT NULL,
    item_index    INTEGER NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('memory', 'context', 'thread')),
    project       TEXT,
    payload       TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'accepted', 'dismissed')),
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    decided_at    TEXT,
    decided_by    TEXT,
    decision_note TEXT,
    UNIQUE (handoff_id, kind, item_index),
    FOREIGN KEY (handoff_id) REFERENCES agent_contract_handoffs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status, id);

-- ---------------------------------------------------------------------------
-- approvals: durable approval lifecycle records (v12 / approval-model-redesign)
-- One row per approval request. Survives session close; queryable cross-session.
-- id carries a P-{uuid4} prefix so it is readable in denial messages and logs.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS approvals (
    id           TEXT PRIMARY KEY,           -- P-{uuid4} prefixed identifier
    agent_id     TEXT,                       -- agent that initiated the request
    session_id   TEXT,                       -- CLAUDE_SESSION_ID at request time
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'approved', 'rejected', 'revoked', 'expired')),
    fingerprint  TEXT,                       -- SHA-256 hex of canonical sealed_payload_json
    payload_json TEXT,                       -- canonical-JSON sealed_payload at REQUESTED time
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    decided_at   TEXT                        -- ISO-8601 UTC when approved/rejected/revoked
);

CREATE INDEX IF NOT EXISTS idx_approvals_status     ON approvals(status);
CREATE INDEX IF NOT EXISTS idx_approvals_agent      ON approvals(agent_id);
CREATE INDEX IF NOT EXISTS idx_approvals_session    ON approvals(session_id);

-- ---------------------------------------------------------------------------
-- approval_events: append-only hash-chained audit log (v12 / approval-model-redesign)
-- Column inventory from plan D15. this_hash is computed by the AFTER INSERT
-- trigger ai_approval_events_hash via the gaia_sha256 scalar function registered
-- at connection time in gaia.store.writer._connect().
-- prev_hash IS NULL for the genesis row (row 0 in the chain per approval).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS approval_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_id   TEXT NOT NULL,                     -- FK -> approvals.id
    event_type    TEXT NOT NULL CHECK (event_type IN (
                      'REQUESTED',
                      'SHOWN',
                      'APPROVED',
                      'REJECTED',
                      'EXECUTED',
                      'FAILED',
                      'NOOP',
                      'REVOKED',
                      'REVERTED'
                  )),
    agent_id      TEXT,
    session_id    TEXT,
    payload_json  TEXT,
    fingerprint   TEXT,
    prev_hash     TEXT,                              -- NULL for genesis row
    this_hash     TEXT,                              -- computed by trigger
    metadata_json TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (approval_id) REFERENCES approvals(id)
);

CREATE INDEX IF NOT EXISTS idx_approval_events_approval  ON approval_events(approval_id, id);
CREATE INDEX IF NOT EXISTS idx_approval_events_type      ON approval_events(event_type);
CREATE INDEX IF NOT EXISTS idx_approval_events_session   ON approval_events(session_id);

-- AFTER INSERT trigger: named placeholder for schema introspection consistency.
-- this_hash is computed by the application layer (gaia.approvals.chain.insert_event)
-- before each INSERT; the trigger is a no-op SELECT that exists so that `gaia doctor`
-- can assert all three expected triggers are present.
-- Note: a real AFTER INSERT + UPDATE-on-same-row conflicts with the BEFORE UPDATE
-- immutability trigger in SQLite; application-layer computation resolves this.
CREATE TRIGGER IF NOT EXISTS ai_approval_events_hash
AFTER INSERT ON approval_events
BEGIN
    SELECT 1;
END;

-- BEFORE UPDATE trigger: enforce append-only invariant.
CREATE TRIGGER IF NOT EXISTS bu_approval_events_immutable
BEFORE UPDATE ON approval_events
BEGIN
    SELECT RAISE(ABORT, 'approval_events is append-only');
END;

-- BEFORE DELETE trigger: enforce append-only invariant.
CREATE TRIGGER IF NOT EXISTS bd_approval_events_immutable
BEFORE DELETE ON approval_events
BEGIN
    SELECT RAISE(ABORT, 'approval_events is append-only');
END;

-- BEFORE UPDATE trigger: enforce that every approvals.status transition has a
-- preceding event in the append-only approval_events chain (Task B audit-
-- immutability gap closure).
--
-- Fires when status changes TO one of the three user-visible terminal statuses
-- (approved / rejected / revoked). For each new status it checks that an event
-- row with the matching event_type exists for this approval_id. Because the
-- canonical write path (store.transition) inserts the event FIRST and then
-- UPDATEs status, the event row is already in the transaction-visible table by
-- the time this trigger fires -- and the check passes. A direct UPDATE that
-- bypasses the write path (no preceding insert_event call) will find COUNT=0
-- and RAISE(ABORT), rolling back the update.
--
-- 'expired' is intentionally excluded: it is a cleanup-layer status (TTL
-- sweep) with no corresponding event_type in the approval_events schema. All
-- other status values ('pending') are only ever written by INSERT in
-- insert_requested(), not by UPDATE, so they are not reachable here.
CREATE TRIGGER IF NOT EXISTS bu_approvals_status_has_event
BEFORE UPDATE OF status ON approvals
WHEN NEW.status != OLD.status AND NEW.status IN ('approved', 'rejected', 'revoked')
BEGIN
    SELECT CASE
        WHEN (
            SELECT COUNT(*) FROM approval_events
             WHERE approval_id = NEW.id
               AND event_type = CASE NEW.status
                                    WHEN 'approved' THEN 'APPROVED'
                                    WHEN 'rejected' THEN 'REJECTED'
                                    WHEN 'revoked'  THEN 'REVOKED'
                                END
        ) = 0
        THEN RAISE(ABORT, 'approvals: status change requires a preceding event in approval_events')
    END;
END;

-- ---------------------------------------------------------------------------
-- project_history: provenance/lineage audit trail for `projects` rows
-- (scan-v2 SV1). trg_project_history fires AFTER UPDATE on `projects` to
-- capture before/after path/workspace/name/status at the SQL layer -- the
-- same pattern as trg_pcc_history / project_context_contracts_history above,
-- applied to `projects` instead of `project_context_contracts`.
--
-- This gives a connected timeline for both move (path/workspace/name change)
-- and soft-delete (status -> 'missing'): every mutation that scan-v2 cares
-- about lands here without the scanner needing to write history explicitly.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project_history (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace         TEXT NOT NULL,  -- FK -> workspaces.name (current workspace at time of change)
    name              TEXT NOT NULL,  -- FK -> projects.name within that workspace (current name at time of change)
    before_path       TEXT,
    after_path        TEXT,
    before_workspace  TEXT,
    after_workspace   TEXT,
    before_name       TEXT,
    after_name        TEXT,
    before_status     TEXT,
    after_status      TEXT,
    changed_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    -- v33: ON DELETE CASCADE -- see memory_history's v33 note above; same
    -- prune-vs-audit-trail rationale.
    FOREIGN KEY (workspace) REFERENCES workspaces(name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_project_history_workspace_name ON project_history(workspace, name);

-- trg_project_history: fires AFTER UPDATE on `projects` whenever path,
-- workspace, name, or status changes (move or soft-delete). Uses `IS NOT`
-- (not `!=`) so a transition to/from NULL (e.g. path cleared) is still
-- detected -- SQL `!=` against NULL is NULL (falsy) and would silently miss
-- it. Runs independently of the projects_fts_update trigger (that one only
-- re-indexes name/role/primary_language into projects_fts and is unaffected
-- by this trigger's columns).
CREATE TRIGGER IF NOT EXISTS trg_project_history
AFTER UPDATE ON projects
WHEN OLD.path IS NOT NEW.path
   OR OLD.workspace IS NOT NEW.workspace
   OR OLD.name IS NOT NEW.name
   OR OLD.status IS NOT NEW.status
BEGIN
    INSERT INTO project_history (
        workspace, name,
        before_path, after_path,
        before_workspace, after_workspace,
        before_name, after_name,
        before_status, after_status,
        changed_at
    ) VALUES (
        NEW.workspace, NEW.name,
        OLD.path, NEW.path,
        OLD.workspace, NEW.workspace,
        OLD.name, NEW.name,
        OLD.status, NEW.status,
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    );
END;

-- ---------------------------------------------------------------------------
-- schema_version: migration ledger.
-- One row per applied schema migration; the highest version is the current
-- live schema. `gaia doctor` reads MAX(version) and compares against the
-- EXPECTED_SCHEMA_VERSION constant baked into the CLI for the running build.
-- min_code_version is the oldest code version that may still write to the
-- database: each seal carries the previous value and only a migration marked
-- `-- gaia-compat: breaking` raises it (scripts/migrations/README.md).
-- checksum is the SHA-256 of the migration file the seal applied (v81).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_version (
    version          INTEGER PRIMARY KEY,
    applied_at       TEXT NOT NULL,
    description      TEXT,
    min_code_version INTEGER,
    checksum         TEXT
);
