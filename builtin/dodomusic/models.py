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
    ), (
        "CREATE TABLE track_artists(track_id INTEGER REFERENCES tracks(id) ON DELETE CASCADE, channel_id INTEGER REFERENCES channels(id), PRIMARY KEY(track_id,channel_id))",
        "INSERT INTO track_artists SELECT id,channel_id FROM tracks",
        "CREATE INDEX artist_tracks ON track_artists(channel_id,track_id)",
        "CREATE TABLE reactions(account_id INTEGER,track_id INTEGER REFERENCES tracks(id) ON DELETE CASCADE,value INTEGER CHECK(value IN (-1,1)),PRIMARY KEY(account_id,track_id))",
        "CREATE TABLE saved_playlists(account_id INTEGER,playlist_id INTEGER REFERENCES playlists(id) ON DELETE CASCADE,PRIMARY KEY(account_id,playlist_id))",
        "CREATE TABLE listening(account_id INTEGER,track_id INTEGER REFERENCES tracks(id) ON DELETE CASCADE,position REAL NOT NULL DEFAULT 0,updated REAL NOT NULL,PRIMARY KEY(account_id,track_id))",
        "CREATE INDEX listening_recent ON listening(account_id,updated DESC)",
    ), (
        "CREATE TEMP TABLE split_artists(track_id INTEGER,name TEXT)",
        """WITH RECURSIVE names(track_id,name,rest) AS (
          SELECT t.id,'',replace(replace(replace(replace(c.name,' & ',','),' feat. ',','),' ft. ',','),';',',')||',' FROM tracks t JOIN channels c ON c.id=t.channel_id WHERE t.source_id IS NOT NULL
          UNION ALL SELECT track_id,trim(substr(rest,1,instr(rest,',')-1)),substr(rest,instr(rest,',')+1) FROM names WHERE rest!='')
          INSERT INTO split_artists SELECT track_id,name FROM names WHERE name!=''""",
        "DELETE FROM split_artists WHERE track_id IN (SELECT track_id FROM split_artists GROUP BY track_id HAVING count(*)<2)",
        "INSERT OR IGNORE INTO channels(source_key,name) SELECT DISTINCT 'youtube:artist:'||lower(name),name FROM split_artists",
        "DELETE FROM track_artists WHERE track_id IN (SELECT track_id FROM split_artists)",
        "INSERT OR IGNORE INTO track_artists SELECT s.track_id,c.id FROM split_artists s JOIN channels c ON c.source_key='youtube:artist:'||lower(s.name)",
        "UPDATE tracks SET channel_id=(SELECT min(channel_id) FROM track_artists a WHERE a.track_id=tracks.id) WHERE id IN (SELECT track_id FROM split_artists)",
        "DELETE FROM channels WHERE source_key IS NOT NULL AND id NOT IN (SELECT channel_id FROM tracks) AND id NOT IN (SELECT channel_id FROM track_artists)",
        "DROP TABLE split_artists",
    ), (
        "ALTER TABLE tracks ADD COLUMN download_enabled INTEGER NOT NULL DEFAULT 0 CHECK(download_enabled IN (0,1))",
        "UPDATE tracks SET download_enabled=1 WHERE source_id IS NOT NULL",
        "CREATE TRIGGER imported_download_insert AFTER INSERT ON tracks WHEN NEW.source_id IS NOT NULL AND NEW.download_enabled=0 BEGIN UPDATE tracks SET download_enabled=1 WHERE id=NEW.id; END",
        "CREATE TRIGGER imported_download_update AFTER UPDATE OF download_enabled,source_id ON tracks WHEN NEW.source_id IS NOT NULL AND NEW.download_enabled=0 BEGIN UPDATE tracks SET download_enabled=1 WHERE id=NEW.id; END",
    ), (
        "CREATE TABLE play_events(account_id INTEGER NOT NULL,track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,token TEXT NOT NULL,played_at REAL NOT NULL,PRIMARY KEY(account_id,token))",
        "CREATE INDEX recent_plays ON play_events(account_id,played_at,track_id)",
        "INSERT INTO play_events SELECT account_id,track_id,'legacy:'||track_id,updated FROM listening",
        "CREATE INDEX reaction_totals ON reactions(track_id,value)",
        "UPDATE listening SET position=0",
    ), (
        "CREATE TABLE channel_follows(account_id INTEGER NOT NULL,channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,PRIMARY KEY(account_id,channel_id))",
        "CREATE INDEX channel_followers ON channel_follows(channel_id,account_id)",
    ), (
        # Keep legacy visibility constraints; restricted tracks remain private to
        # older readers. The extra flag grants access only through current follows.
        "ALTER TABLE tracks ADD COLUMN followers_only INTEGER NOT NULL DEFAULT 0 CHECK(followers_only IN (0,1) AND (followers_only=0 OR visibility='private'))",
        "ALTER TABLE import_jobs ADD COLUMN followers_only INTEGER NOT NULL DEFAULT 0 CHECK(followers_only IN (0,1) AND (followers_only=0 OR visibility='private'))",
    ), (
        "ALTER TABLE tracks ADD COLUMN lyrics TEXT NOT NULL DEFAULT ''",
    ), (
        "ALTER TABLE playlists ADD COLUMN folder_upload INTEGER NOT NULL DEFAULT 0 CHECK(folder_upload IN (0,1) AND (folder_upload=0 OR visibility='private'))",
        "ALTER TABLE tracks ADD COLUMN folder_playlist_id INTEGER REFERENCES playlists(id) ON DELETE CASCADE CHECK(folder_playlist_id IS NULL OR (visibility='private' AND followers_only=0 AND download_enabled=0))",
        "CREATE INDEX folder_tracks ON tracks(folder_playlist_id)",
    )))
