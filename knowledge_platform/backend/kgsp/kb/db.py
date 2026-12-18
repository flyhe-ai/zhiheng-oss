"""SQLite storage for the local knowledge workspace."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY NOT NULL,
    username TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','reviewer','reader','agent')),
    groups_json TEXT NOT NULL,
    api_hash TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires REAL NOT NULL CHECK (typeof(expires) = 'real')
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    root TEXT NOT NULL,
    groups_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created REAL NOT NULL DEFAULT (unixepoch()),
    last_scan REAL,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(id),
    state TEXT NOT NULL DEFAULT 'queued',
    due REAL NOT NULL DEFAULT 0,
    created REAL NOT NULL DEFAULT (unixepoch()),
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_token TEXT,
    lease_until REAL NOT NULL DEFAULT 0,
    error TEXT,
    finished REAL
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(state,due,created);
CREATE INDEX IF NOT EXISTS jobs_source ON jobs(source_id,state);

CREATE TABLE IF NOT EXISTS objects (
    id TEXT PRIMARY KEY NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(id),
    source_key TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT,
    latest_revision TEXT,
    active_revision TEXT,
    deleted INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0,1)),
    updated REAL NOT NULL DEFAULT (unixepoch()),
    UNIQUE(source_id,source_key),
    FOREIGN KEY (id,latest_revision) REFERENCES revisions(object_id,id),
    FOREIGN KEY (id,active_revision) REFERENCES revisions(object_id,id)
);
CREATE TABLE IF NOT EXISTS revisions (
    id TEXT PRIMARY KEY NOT NULL,
    object_id TEXT NOT NULL REFERENCES objects(id),
    content_hash TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    created REAL NOT NULL DEFAULT (unixepoch()),
    size INTEGER,
    summary TEXT,
    UNIQUE(object_id,id)
);
CREATE INDEX IF NOT EXISTS revisions_object ON revisions(object_id,created DESC);
CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY NOT NULL,
    revision_id TEXT NOT NULL REFERENCES revisions(id),
    locator TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_revision ON evidence(revision_id);
CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY NOT NULL,
    object_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    created REAL NOT NULL DEFAULT (unixepoch()),
    decided REAL,
    decided_by TEXT,
    FOREIGN KEY (object_id,revision_id) REFERENCES revisions(object_id,id)
);
CREATE INDEX IF NOT EXISTS proposals_pending ON proposals(state,created);
CREATE INDEX IF NOT EXISTS proposals_object ON proposals(object_id,state);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    detail TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_target_action ON audit(target,action);
"""


class Connection(sqlite3.Connection):
    """Allow instrumentation before entering the block, then commit or roll back and close."""
    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


class Database:
    def __init__(self, home: Path):
        self.home = Path(home).resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.blobs = self.home / "objects"
        self.blobs.mkdir(mode=0o700, exist_ok=True)
        self.path = self.home / "knowledge.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15, factory=Connection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def transaction(self):
        # Lock before reading so concurrent claim/setup operations cannot both win.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def rows(self, sql, params=()):
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, params)]

    def one(self, sql, params=()):
        with self.connect() as db:
            row = db.execute(sql, params).fetchone()
            return dict(row) if row is not None else None
