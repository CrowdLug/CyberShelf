CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK(length(username) BETWEEN 3 AND 40),
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0 CHECK(is_admin IN (0, 1)),
    created_at INTEGER NOT NULL DEFAULT (unixepoch())
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL CHECK(length(trim(title)) BETWEEN 1 AND 200),
    description TEXT NOT NULL DEFAULT '' CHECK(length(description) <= 5000),
    item_type TEXT NOT NULL CHECK(item_type IN ('movie','book','music','article','game','other')),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    view_count INTEGER NOT NULL DEFAULT 0 CHECK(view_count >= 0),
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    updated_at INTEGER NOT NULL DEFAULT (unixepoch()),
    deleted_at INTEGER,
    UNIQUE(owner_id, id)
);

CREATE TABLE IF NOT EXISTS collections (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL COLLATE NOCASE CHECK(length(trim(name)) BETWEEN 1 AND 80),
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    UNIQUE(owner_id, id),
    UNIQUE(owner_id, name)
);

CREATE TABLE IF NOT EXISTS collection_items (
    owner_id INTEGER NOT NULL,
    collection_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    added_at INTEGER NOT NULL DEFAULT (unixepoch()),
    PRIMARY KEY(collection_id, item_id),
    FOREIGN KEY(owner_id, collection_id) REFERENCES collections(owner_id, id) ON DELETE CASCADE,
    FOREIGN KEY(owner_id, item_id) REFERENCES items(owner_id, id)
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    from_item_id INTEGER NOT NULL,
    to_item_id INTEGER NOT NULL,
    relation_type TEXT NOT NULL CHECK(length(trim(relation_type)) BETWEEN 1 AND 40),
    reason TEXT NOT NULL DEFAULT '' CHECK(length(reason) <= 500),
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    CHECK(from_item_id <> to_item_id),
    UNIQUE(owner_id, from_item_id, to_item_id, relation_type),
    FOREIGN KEY(owner_id, from_item_id) REFERENCES items(owner_id, id),
    FOREIGN KEY(owner_id, to_item_id) REFERENCES items(owner_id, id)
);

CREATE TABLE IF NOT EXISTS item_revisions (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id),
    version INTEGER NOT NULL CHECK(version >= 1),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    item_type TEXT NOT NULL,
    operation TEXT NOT NULL CHECK(operation IN ('create','update','delete')),
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    UNIQUE(item_id, version)
);

CREATE TABLE IF NOT EXISTS sync_jobs (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id),
    target_version INTEGER NOT NULL CHECK(target_version >= 1),
    operation TEXT NOT NULL CHECK(operation IN ('upsert','delete')),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','processing','done','skipped','failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
    next_run_at INTEGER NOT NULL DEFAULT (unixepoch()),
    claimed_at INTEGER,
    last_error TEXT,
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    finished_at INTEGER,
    claim_token TEXT,
    UNIQUE(item_id, target_version, operation)
);

CREATE TABLE IF NOT EXISTS activity_logs (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    item_id INTEGER REFERENCES items(id),
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL DEFAULT (unixepoch())
);

CREATE VIRTUAL TABLE IF NOT EXISTS item_fts USING fts5(
    title UNINDEXED, description UNINDEXED, tokens, tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL REFERENCES users(id),
    item_id INTEGER NOT NULL REFERENCES items(id),
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    PRIMARY KEY(user_id,item_id)
);

CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL CHECK(length(trim(body)) BETWEEN 1 AND 1000),
    created_at INTEGER NOT NULL DEFAULT (unixepoch())
);

CREATE INDEX IF NOT EXISTS idx_favorites_item ON favorites(item_id,created_at);
CREATE INDEX IF NOT EXISTS idx_comments_item ON comments(item_id,created_at DESC);
CREATE INDEX IF NOT EXISTS idx_view_recent ON activity_logs(item_id,user_id,created_at DESC) WHERE action='view';

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY,
    author_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL, description TEXT NOT NULL, item_type TEXT NOT NULL,
    creator TEXT NOT NULL, release_year TEXT NOT NULL, tags TEXT NOT NULL,
    cover_url TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
    cover_image BLOB,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','returned')),
    note TEXT NOT NULL DEFAULT '', reviewer_id INTEGER REFERENCES users(id),
    item_id INTEGER UNIQUE REFERENCES items(id), round INTEGER NOT NULL DEFAULT 1,
    updated_at INTEGER NOT NULL DEFAULT (unixepoch()),
    CHECK ((status='approved') = (item_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_submissions_queue ON submissions(status,updated_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS idx_submissions_author ON submissions(author_id,updated_at DESC,id DESC);

CREATE TABLE IF NOT EXISTS submission_files (
    submission_id INTEGER PRIMARY KEY REFERENCES submissions(id) ON DELETE CASCADE,
    filename TEXT NOT NULL, mime TEXT NOT NULL, content BLOB NOT NULL
);
