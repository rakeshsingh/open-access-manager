CREATE TABLE identity (
  id          text PRIMARY KEY,
  kind        text NOT NULL CHECK (kind IN ('person', 'system', 'agent')),
  name        text NOT NULL,
  email       text,
  status      text NOT NULL CHECK (status IN ('active', 'inactive')),
  manager_id  text REFERENCES identity(id) DEFERRABLE INITIALLY DEFERRED,
  sponsor_id  text REFERENCES identity(id) DEFERRABLE INITIALLY DEFERRED,
  department  text,
  job_family  text,
  job_level   int,
  location    text,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (kind = 'person' OR sponsor_id IS NOT NULL)
);
CREATE INDEX ON identity (manager_id);
CREATE INDEX ON identity (sponsor_id);
CREATE INDEX ON identity (department);
CREATE INDEX ON identity (job_family, job_level);

CREATE TABLE role (
  id                    text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
  name                  text NOT NULL,
  description           text NOT NULL DEFAULT '',
  risk_tier             text NOT NULL CHECK (risk_tier IN ('low', 'medium', 'high')),
  archived              boolean NOT NULL DEFAULT false,
  created_by            text NOT NULL,
  created_at            timestamptz NOT NULL DEFAULT now(),
  computed_at           timestamptz,
  -- Set while a large removal waits for a person to approve it. The hash
  -- identifies exactly which members would be removed.
  hold_hash             text,
  hold_removals         int,
  hold_total            int,
  approved_removal_hash text
);

-- Dynamic membership. Only one version can be active and one waiting.
CREATE TABLE role_rule (
  role_id     text NOT NULL REFERENCES role(id),
  version     int  NOT NULL,
  definition  jsonb NOT NULL,
  fields      text[] NOT NULL,
  status      text NOT NULL CHECK (status IN ('draft', 'active', 'retired', 'rejected')),
  created_by  text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  decided_by  text,
  decided_at  timestamptz,
  PRIMARY KEY (role_id, version)
);
CREATE UNIQUE INDEX one_active_rule ON role_rule (role_id) WHERE status = 'active';
CREATE UNIQUE INDEX one_draft_rule ON role_rule (role_id) WHERE status = 'draft';

-- Static membership, nesting, ownership and exclusions.
CREATE TABLE role_assignment (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  role_id            text NOT NULL REFERENCES role(id),
  relation           text NOT NULL CHECK (relation IN ('owner', 'maintainer', 'member', 'excluded')),
  holder_identity_id text REFERENCES identity(id),
  holder_role_id     text REFERENCES role(id),
  valid_from         timestamptz NOT NULL DEFAULT now(),
  valid_until        timestamptz NOT NULL DEFAULT 'infinity',
  reason             text NOT NULL DEFAULT '',
  granted_by         text NOT NULL,
  granted_at         timestamptz NOT NULL DEFAULT now(),
  ended_by           text,
  CHECK (num_nonnulls(holder_identity_id, holder_role_id) = 1),
  CHECK (holder_role_id IS DISTINCT FROM role_id),
  CHECK (valid_until >= valid_from)
);
CREATE INDEX ON role_assignment (role_id, relation);
CREATE INDEX ON role_assignment (holder_identity_id);
CREATE INDEX ON role_assignment (holder_role_id);

-- Calculated membership: one row per reason. Always rebuildable.
CREATE TABLE effective_member (
  role_id     text NOT NULL REFERENCES role(id),
  identity_id text NOT NULL REFERENCES identity(id),
  source_type text NOT NULL CHECK (source_type IN ('rule', 'static', 'nested')),
  source_id   text NOT NULL,  -- rule version, or role_assignment.id
  valid_until timestamptz NOT NULL,
  PRIMARY KEY (role_id, identity_id, source_type, source_id)
);
CREATE INDEX ON effective_member (identity_id);

-- What readers should use. Expiry, termination and archiving apply at once,
-- even when the worker is behind.
CREATE VIEW current_member AS
SELECT e.role_id, e.identity_id, max(e.valid_until) AS valid_until
FROM effective_member e
JOIN identity i ON i.id = e.identity_id AND i.status = 'active'
JOIN role r ON r.id = e.role_id AND NOT r.archived
WHERE e.valid_until > now()
GROUP BY e.role_id, e.identity_id;

CREATE TABLE recompute_job (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  role_id    text NOT NULL REFERENCES role(id),
  priority   int NOT NULL DEFAULT 5,
  run_after  timestamptz NOT NULL DEFAULT now(),
  attempts   int NOT NULL DEFAULT 0,
  failed     boolean NOT NULL DEFAULT false,
  last_error text,
  cause      text NOT NULL
);
CREATE INDEX ON recompute_job (priority, run_after, id) WHERE NOT failed;
CREATE INDEX ON recompute_job (role_id);

-- Changes for downstream consumers. xid lets readers skip rows whose
-- neighbours have not committed yet, so none are ever missed.
CREATE TABLE outbox (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  xid        xid8 NOT NULL DEFAULT pg_current_xact_id(),
  type       text NOT NULL,
  subject_id text NOT NULL,
  payload    jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON outbox (xid, id);

CREATE TABLE audit_event (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at         timestamptz NOT NULL DEFAULT now(),
  actor      text NOT NULL,
  action     text NOT NULL,
  role_id    text,
  detail     jsonb NOT NULL
);
CREATE INDEX ON audit_event (role_id, id DESC);

CREATE FUNCTION refuse_audit_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_event is append-only';
END $$;
CREATE TRIGGER audit_event_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_event
  FOR EACH STATEMENT EXECUTE FUNCTION refuse_audit_change();

CREATE TABLE worker_state (
  only_row     boolean PRIMARY KEY DEFAULT true CHECK (only_row),
  heartbeat_at timestamptz,
  full_run_at  timestamptz NOT NULL DEFAULT now()
);
INSERT INTO worker_state DEFAULT VALUES;
