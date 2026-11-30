CREATE TABLE guild_settings (
    guild_id INTEGER PRIMARY KEY,
    staff_restricted INTEGER NOT NULL DEFAULT 0 CHECK (staff_restricted IN (0, 1))
);
CREATE TABLE autorole_settings (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1))
);
CREATE TABLE auto_roles (
    guild_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, role_id)
);
CREATE TABLE moderation_history (
    id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor_id INTEGER NOT NULL,
    target_id INTEGER,
    reason TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX history_guild_actor ON moderation_history (guild_id, actor_id, id DESC);
CREATE TABLE warnings (
    id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX warnings_member ON warnings (guild_id, user_id, id DESC);
CREATE TABLE channel_locks (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    previous INTEGER CHECK (previous IS NULL OR previous IN (0, 1)),
    PRIMARY KEY (guild_id, channel_id)
);
CREATE TABLE ticket_settings (
    guild_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    category_id INTEGER,
    staff_role_id INTEGER,
    allow_multiple INTEGER NOT NULL DEFAULT 0 CHECK (allow_multiple IN (0, 1)),
    PRIMARY KEY (guild_id, kind)
);
CREATE TABLE tickets (
    id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL UNIQUE,
    opener_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    staff_role_id INTEGER,
    status TEXT NOT NULL CHECK (status IN ('open', 'closed', 'deleted')),
    claimed_by INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    closed_at TEXT
);
CREATE INDEX tickets_open_by_opener ON tickets (guild_id, opener_id, status);
CREATE TABLE ticket_members (
    ticket_id INTEGER NOT NULL REFERENCES tickets (id) ON DELETE CASCADE,
    member_id INTEGER NOT NULL,
    PRIMARY KEY (ticket_id, member_id)
);
CREATE TABLE ticket_events (
    id INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets (id) ON DELETE CASCADE,
    actor_id INTEGER,
    action TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE embed_templates (
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (guild_id, name)
);
CREATE TABLE logging_configuration (
    guild_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    channel_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, category)
);
CREATE TABLE staff_configuration (
    guild_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    capabilities TEXT NOT NULL,
    PRIMARY KEY (guild_id, role_id)
);
CREATE TABLE automation_settings (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
);
CREATE TABLE permission_presets (
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    permissions INTEGER NOT NULL,
    PRIMARY KEY (guild_id, name)
);
