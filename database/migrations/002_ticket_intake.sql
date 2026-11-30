ALTER TABLE tickets ADD COLUMN subject TEXT;
ALTER TABLE tickets ADD COLUMN intake_details TEXT;

CREATE TABLE ticket_forms (
    guild_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    prompt TEXT NOT NULL CHECK (length(prompt) BETWEEN 1 AND 45),
    PRIMARY KEY (guild_id, kind)
);
