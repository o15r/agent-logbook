-- Agent Logbook schema. Idempotent: applied on every start.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ---------- Login (single user, but a table keeps it simple) ----------
CREATE TABLE IF NOT EXISTS users (
    id                serial PRIMARY KEY,
    username          text NOT NULL UNIQUE,
    password_hash     text NOT NULL,
    totp_secret       text,                       -- encrypted with LOGBOOK_SECRET_KEY
    totp_confirmed    boolean NOT NULL DEFAULT false,
    totp_last_counter bigint NOT NULL DEFAULT 0,
    failed_logins     integer NOT NULL DEFAULT 0,
    locked_until      timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now(),
    last_login_at     timestamptz
);
CREATE TABLE IF NOT EXISTS web_sessions (
    token_hash  text PRIMARY KEY,
    user_id     integer NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind        text NOT NULL CHECK (kind IN ('pending', 'full')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_codes (
    id         serial PRIMARY KEY,
    user_id    integer NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash  text NOT NULL,
    used_at    timestamptz
);

-- ---------- Accounts and sources ----------
-- An account is a label for one subscription/login at a provider ("work", "client A").
CREATE TABLE IF NOT EXISTS accounts (
    id        serial PRIMARY KEY,
    provider  text NOT NULL,                      -- anthropic, openai, opencode, ...
    label     text NOT NULL,
    plan      text NOT NULL DEFAULT '',
    UNIQUE (provider, label)
);
-- A source is something that uploads: a hook, a collector, a poller or the upload form.
CREATE TABLE IF NOT EXISTS sources (
    id            serial PRIMARY KEY,
    name          text NOT NULL,
    kind          text NOT NULL CHECK (kind IN ('hook', 'collector', 'poller', 'upload')),
    account_id    integer REFERENCES accounts(id) ON DELETE SET NULL,  -- fixed account, else taken from payload
    token_hash    text NOT NULL UNIQUE,
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_seen_at  timestamptz,
    last_machine  text,
    revoked_at    timestamptz
);

-- ---------- Folders ----------
CREATE TABLE IF NOT EXISTS folders (
    id         serial PRIMARY KEY,
    parent_id  integer REFERENCES folders(id) ON DELETE CASCADE,
    name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    position   integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS folders_parent ON folders(parent_id);

-- ---------- Sessions ----------
CREATE TABLE IF NOT EXISTS sessions (
    id                     bigserial PRIMARY KEY,
    agent                  text NOT NULL,          -- claude_code, codex, opencode
    external_id            text NOT NULL,          -- the agent's own session id
    account_id             integer REFERENCES accounts(id) ON DELETE SET NULL,
    origin                 text NOT NULL DEFAULT 'local' CHECK (origin IN ('cloud', 'remote', 'local', 'upload')),
    machine                text NOT NULL DEFAULT '',
    cwd                    text NOT NULL DEFAULT '',
    git_branch             text NOT NULL DEFAULT '',
    remote_id              text NOT NULL DEFAULT '',   -- cloud/remote session id of the agent's web app
    agent_title            text NOT NULL DEFAULT '',   -- title the agent itself gave
    title                  text NOT NULL DEFAULT '',   -- title shown in Agent Logbook
    title_locked           boolean NOT NULL DEFAULT false,
    summary                text NOT NULL DEFAULT '',
    models                 text[] NOT NULL DEFAULT '{}',
    agent_version          text NOT NULL DEFAULT '',
    started_at             timestamptz,
    last_activity_at       timestamptz,
    status                 text NOT NULL DEFAULT '',
    input_tokens           bigint NOT NULL DEFAULT 0,
    output_tokens          bigint NOT NULL DEFAULT 0,
    cache_read_tokens      bigint NOT NULL DEFAULT 0,
    cache_creation_tokens  bigint NOT NULL DEFAULT 0,
    context_tokens         bigint NOT NULL DEFAULT 0,  -- tokens in the context window at the last turn
    context_window         bigint NOT NULL DEFAULT 0,
    cost_usd               numeric(12, 4) NOT NULL DEFAULT 0,  -- API-price equivalent reported by the agent
    message_count          integer NOT NULL DEFAULT 0,
    folder_id              integer REFERENCES folders(id) ON DELETE SET NULL,
    resume_url             text NOT NULL DEFAULT '',
    resume_command         text NOT NULL DEFAULT '',
    created_at             timestamptz NOT NULL DEFAULT now(),
    updated_at             timestamptz NOT NULL DEFAULT now(),
    UNIQUE (agent, external_id)
);
CREATE INDEX IF NOT EXISTS sessions_folder ON sessions(folder_id);
CREATE INDEX IF NOT EXISTS sessions_activity ON sessions(last_activity_at DESC);

-- Every uploaded line, slimmed and redacted, so sessions can be re-parsed when an adapter improves.
CREATE TABLE IF NOT EXISTS events (
    id          bigserial PRIMARY KEY,
    session_id  bigint NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    line_hash   text NOT NULL,
    type        text NOT NULL DEFAULT '',
    ts          timestamptz,
    data        jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, line_hash)
);

-- Searchable conversation text: one row per user or assistant text message.
CREATE TABLE IF NOT EXISTS messages (
    id           bigserial PRIMARY KEY,
    session_id   bigint NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    external_id  text NOT NULL,
    role         text NOT NULL CHECK (role IN ('user', 'assistant')),
    ts           timestamptz,
    model        text NOT NULL DEFAULT '',
    text         text NOT NULL,
    tool_names   text[] NOT NULL DEFAULT '{}',
    sidechain    boolean NOT NULL DEFAULT false,
    tsv          tsvector GENERATED ALWAYS AS (
                   to_tsvector('simple', text) || to_tsvector('german', text) || to_tsvector('english', text)
                 ) STORED,
    UNIQUE (session_id, external_id)
);
CREATE INDEX IF NOT EXISTS messages_session_ts ON messages(session_id, ts);
CREATE INDEX IF NOT EXISTS messages_tsv ON messages USING gin(tsv);
CREATE INDEX IF NOT EXISTS messages_trgm ON messages USING gin(text gin_trgm_ops);

-- Token usage per model response (one response can span several transcript lines).
CREATE TABLE IF NOT EXISTS responses (
    session_id             bigint NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    response_id            text NOT NULL,
    model                  text NOT NULL DEFAULT '',
    ts                     timestamptz,
    input_tokens           bigint NOT NULL DEFAULT 0,
    output_tokens          bigint NOT NULL DEFAULT 0,
    cache_read_tokens      bigint NOT NULL DEFAULT 0,
    cache_creation_tokens  bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, response_id)
);

-- Parts of a session that belong to another topic.
CREATE TABLE IF NOT EXISTS segments (
    id               bigserial PRIMARY KEY,
    session_id       bigint NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    from_message_id  bigint REFERENCES messages(id) ON DELETE SET NULL,
    to_message_id    bigint REFERENCES messages(id) ON DELETE SET NULL,
    title            text NOT NULL DEFAULT '',
    folder_id        integer REFERENCES folders(id) ON DELETE SET NULL,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS titles (
    id          bigserial PRIMARY KEY,
    session_id  bigint NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    title       text NOT NULL,
    reason      text NOT NULL,                    -- agent, llm, manual
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- ---------- Subscription usage ----------
CREATE TABLE IF NOT EXISTS usage_snapshots (
    id           bigserial PRIMARY KEY,
    account_id   integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    window_name  text NOT NULL,                   -- five_hour, seven_day, overage, credits, energy
    utilization  numeric(6, 4),                   -- 0..1, if known
    amount       numeric(14, 4),                  -- remaining amount, if known (credits, energy)
    resets_at    timestamptz,
    status       text NOT NULL DEFAULT '',
    observed_at  timestamptz NOT NULL,
    source       text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS usage_latest ON usage_snapshots(account_id, window_name, observed_at DESC);

-- Fix resume commands of Windows sessions stored before 0.2 (PowerShell 5.1 has no "&&")
UPDATE sessions SET resume_command = replace(resume_command, '" && claude --resume', '"; claude --resume')
 WHERE agent = 'claude_code' AND cwd ~ '^[A-Za-z]:[\\/]' AND resume_command LIKE '%" && claude --resume%';

-- Claude desktop app: its own session id (local_...) and title, sent by the hook (0.3)
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS app_session_id text NOT NULL DEFAULT '';

-- Trash (0.4): deleted sessions are hidden; purged ones keep only a stub so the hook cannot bring them back
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS deleted_at timestamptz;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS purged boolean NOT NULL DEFAULT false;

-- 0.7: OpenCode accounts are no longer tied to one provider
UPDATE accounts SET provider = 'opencode'
WHERE provider = 'melious'
  AND NOT EXISTS (SELECT 1 FROM accounts o WHERE o.provider = 'opencode' AND o.label = accounts.label);
