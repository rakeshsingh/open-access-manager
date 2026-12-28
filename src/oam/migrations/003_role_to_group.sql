-- Roles are now called groups: a named set of members, holding no permissions.
-- GROUP is a reserved word in SQL, hence access_group.
ALTER TABLE role RENAME TO access_group;
ALTER TABLE role_rule RENAME TO group_rule;
ALTER TABLE role_assignment RENAME TO group_assignment;

ALTER TABLE group_rule RENAME COLUMN role_id TO group_id;
ALTER TABLE group_assignment RENAME COLUMN role_id TO group_id;
ALTER TABLE group_assignment RENAME COLUMN holder_role_id TO holder_group_id;
ALTER TABLE effective_member RENAME COLUMN role_id TO group_id;
ALTER TABLE recompute_job RENAME COLUMN role_id TO group_id;
ALTER TABLE audit_event RENAME COLUMN role_id TO group_id;
ALTER VIEW current_member RENAME COLUMN role_id TO group_id;

-- Events that other systems have not read yet use the new names too.
-- audit_event is append-only, so its older entries keep the names they had.
UPDATE outbox SET type = 'group.' || substr(type, 6) WHERE type LIKE 'role.%';
