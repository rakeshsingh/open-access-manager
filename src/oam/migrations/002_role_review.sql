-- The last time an owner confirmed that a role's members still need it.
-- Earlier reviews stay in audit_event.
ALTER TABLE role
  ADD COLUMN reviewed_at timestamptz,
  ADD COLUMN reviewed_by text;
