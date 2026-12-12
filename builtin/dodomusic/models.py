"""Lazy service-local schema; shared account IDs remain the ownership boundary."""
from dodo.storage import SQLiteStore


def music_store(path):
    return SQLiteStore(path, migrations=((
        """CREATE TABLE channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER UNIQUE,
            source_key TEXT UNIQUE,
            name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 120),
            description TEXT NOT NULL DEFAULT '', cover TEXT,
            CHECK(owner_id IS NOT NULL OR source_key IS NOT NULL))""",
        """CREATE TABLE tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL REFERENCES channels(id),
            title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
            visibility TEXT NOT NULL CHECK(visibility IN ('public','private')),
            audio TEXT NOT NULL, cover TEXT, duration REAL NOT NULL,
            source_id TEXT UNIQUE,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')))""",
        "CREATE INDEX tracks_visibility ON tracks(visibility, id DESC)",
        "CREATE INDEX tracks_owner ON tracks(owner_id, id DESC)",
        "CREATE INDEX tracks_channel ON tracks(channel_id, visibility, id DESC)",
        """CREATE TABLE playlists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL, title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            visibility TEXT NOT NULL CHECK(visibility IN ('public','private')),
            cover TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')))""",
        "CREATE INDEX playlists_owner ON playlists(owner_id, id DESC)",
        "CREATE INDEX playlists_visibility ON playlists(visibility, id DESC)",
        """CREATE TABLE playlist_tracks (
            playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
            track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            PRIMARY KEY(playlist_id,track_id))""",
        "CREATE INDEX playlist_order ON playlist_tracks(playlist_id,position,track_id)",
        """CREATE TABLE import_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL, video_id TEXT NOT NULL,
            visibility TEXT NOT NULL CHECK(visibility IN ('public','private')),
            state TEXT NOT NULL DEFAULT 'queued'
                CHECK(state IN ('queued','running','done','failed')),
            code TEXT NOT NULL DEFAULT '',
            track_id INTEGER REFERENCES tracks(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')))""",
        "CREATE INDEX import_queue ON import_jobs(state,id)",
    ),))
