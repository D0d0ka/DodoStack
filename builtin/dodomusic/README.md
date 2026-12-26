# Dodo Music

Bundled DodoStack music service with a dark, responsive interface, local audio
player, channels, artwork and public/private tracks and playlists. All listeners
sign in with their shared DodoStack account. “Public” means signed-in members of
this workspace. Private tracks stay private even inside public playlists.

## Service Store guide

Install this bundled service through **Admin → Service Store** as a workspace owner, then open it from the workspace or its administration tab. Use **Read guide** on its store card to view this README before installation. After installation, the guide shows the installed version, including while the service is disabled.

Owners can expand **Visibility** to choose **All members** or **Admins only**. The latter permits owners and administrators explicitly granted this service's permission. Save to apply the choice through a workspace restart. Service visibility and permissions for individual records or administrative actions are separate checks.

Configuration and personal data belong in the installed `services/` copy. Install updates through Service Store so declared data paths are preserved; editing bundled source alone does not update a running installation.

## Using the service

Install **Dodo Music** from the owner's Service Store, then open its workspace
card (`dodomusic.localhost` with the default host configuration). This directory
is bundled source, not an active installation; no personal database is created
by importing or discovering it. Run the workspace with `.venv/bin/python server.py`.

Upload MP3, M4A/MP4 audio, AAC, WAV, FLAC, OGG, OPUS or WebM, up to 256 MiB and six
hours per track. FFmpeg and FFprobe must be available on PATH. Audio is validated
and encoded as AAC in an M4A container with two threads; conversion has a 15-minute
timeout. Uploaded images accept JPG/PNG/WebP up to 12 MiB and 25 megapixels, are
re-encoded locally and resized to at most 1600 pixels. If omitted, artwork uses
the supplied Dodo Music logo. Each account owns one editable channel. New uploads and YouTube imports default to Everyone (all signed-in members).
Playlists default to private; existing track visibility is preserved when editing. Owners can edit/delete their own items, add
accessible tracks to playlists, remove/reorder tracks and change visibility.

The player supports seeking, volume, previous/next, shuffle, repeat, an in-memory
queue and system Media Session metadata. Navigation between service pages keeps
playback running. Native form submissions reload the page. Browse and channel queues contain the current page (24 tracks); playlist queues
include the entire playlist, up to 2,000 tracks. Private
media uses authenticated, ownership-checked routes with no-store caching and
supports HTTP byte ranges. Metadata and audio are not saved in browser storage.

Workspace administration → **Dodo Music** (`/admin/dodomusic/imports`) accepts an
individual HTTPS YouTube Music/YouTube watch link or youtu.be link. The server
canonicalizes its video ID; playlist parameters do not trigger playlist downloads.
It uses the workspace's `yt-dlp` dependency, best available audio and FFmpeg. See
[yt-dlp's documentation](https://github.com/yt-dlp/yt-dlp#embedding-yt-dlp) for the
upstream downloader. Only approved owners or administrators explicitly granted
the Dodo Music permission can queue/retry imports by default. Set
`DODOMUSIC_YOUTUBE_IMPORT_ALL=true` in the installed service's `.env` and restart
to allow every approved member to import through the service's YouTube import link
(`/youtube-imports`). `false` (the default) restricts imports to owners and Dodo Music
admins. Members see and retry only their own jobs. Permission is rechecked before
download and before publishing. Only import content you have permission to store
and share. Some YouTube content may be unavailable to the downloader.

One background worker processes a durable queue (maximum 20 waiting/active jobs).
Downloads are time/size bounded and diagnostics are discarded; status stores only
fixed error codes. Successful media and job completion commit together. Failed
imports roll back new files, can be retried and do not leave partial tracks.
After a worker restart, opening the import admin page recovers interrupted jobs;
its status refreshes while work is pending. Artist channels use YouTube's stable
source channel ID and never merge into member channels by display name. Imported
tracks belong to the importing shared account; that account can edit/delete them.
An existing YouTube video ID cannot be imported twice. If no valid thumbnail is
available, the local logo is used.

All data is under `instance/`: `music.sqlite3` and `media/{audio,covers,temp}`.
The manifest declares `instance/` and `.env` for standard backup/restore and
preservation on service updates. Do not copy data into bundled source. Offline
cleanup uses the root cleanup runner or this `cleanup.py`: default/dry-run is
read-only, apply requires stopping all services, referenced files are preserved,
and only unreferenced regular files older than 48 hours are eligible. Pending
imports defer sweeping; an incomplete or unknown schema fails closed.

Isolated verification from the repository root:

```sh
.venv/bin/python -m unittest checks.test_dodomusic -v
.venv/bin/python -m unittest checks.test_service_discovery -v
node --check builtin/dodomusic/static/music.js
```

Checks use temporary workspaces/accounts, real loopback HTTP, FFmpeg/FFprobe and
stubbed YouTube downloads. They never use personal stores or external networks.

Music discovery includes a personal Feed, likes/dislikes, artist channels, searchable public playlists and saved playlists. The Playlists collection contains only owned and saved still-public lists. Listening history and the current position are stored per account. On page load, only the bottom player restores the last track paused at its saved position. Autoplay tries another accessible track when the queue ends, preferring the current artist and excluding dislikes. Imported structured artist credits create separate linked channels; legacy comma/ampersand-separated credits migrate without duplicating audio.

The automatic private Liked music collection follows positive reactions; unliking or disliking removes the track immediately on the next collection load. Player and track-page thumb controls share the same rating. Artist search shows round artwork and public-track counts, without invented subscriber counts. Service form submissions keep the audio element alive. Every explicit track selection and automatic transition starts from zero. Only initial bottom-player restoration reads the saved position; its Play button continues from there. The two playback modes are Autoplay and Repeat one. Run `node --test checks/test_music_player.cjs` for client regressions.

Manual uploads offer an Allow audio downloads checkbox (default off), also editable later. YouTube imports always allow downloads, including earlier imports. Enabled tracks show Download audio on the track page; the authenticated attachment route enforces track visibility and uses a sanitized M4A filename. This option controls the download feature; playable audio still reaches the listener’s browser. Schema v4 migrates existing records without replacing media. Home opens Last listened, Most listened (your last 30 days), Try these (12 random accessible tracks per request) and playlists recommended from your listening and shared artist credits. Recommendations consider all credited artists from likes/history and exclude dislikes. Shelf Play buttons queue just that shelf.

Schema v5 stores qualified play events per account with idempotent playback tokens; a play counts after 30 seconds or half the track, whichever is shorter. Legacy recent history contributes one known play per track. The initial schema v5 migration cleared former offsets; current playback saves fresh offsets for bottom-player restoration. Feed and Explore support a three-dot button and right-click actions: Play next, Add to playlist, Like and Dislike. Reaction totals are visible to every signed-in listener with access to the track; individual account identities remain private.

Open another member’s or artist’s channel and choose **Follow**; **Unfollow** removes it. The feed shows **Following** only while you follow at least one channel, with up to 12 newest accessible, non-disliked tracks from those channels (including credited artists). Following never grants access to private tracks. Follows persist per shared account in schema v6.

Channels display their follower count. In the feed’s Following section, **View all followed channels** opens your complete, paginated channel list. Tracks and imports also offer **Followers only**: the uploader and current followers of the uploader’s member channel can listen. Following an imported artist alone grants no access. Unfollowing removes access on subsequent requests, including playlist queues, search, artwork, downloads and linked media. Playlists retain their existing private/public choices. Schema v7 preserves existing tracks, jobs and follows.
