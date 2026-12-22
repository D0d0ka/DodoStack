# TubeAudio

Convert an individual YouTube video into a private MP3 or MP4 download. Conversion history and downloaded files belong to your signed-in DodoStack account.

## Get started

1. As an owner, install **TubeAudio** from **Admin → Service Store**.
2. Make sure FFmpeg and FFprobe are available to the server. Service Store installs the service's Python requirements, including yt-dlp.
3. Open TubeAudio from the workspace and paste an individual YouTube video URL.
4. Choose audio or video and a quality, start conversion, then download the result.

## Formats and limits

- MP3 audio: 128, 192 or 320 kbps.
- MP4 video: target resolution up to 360p, 720p or 1080p, subject to source availability.
- Maximum media duration: three hours. Maximum downloaded media size: 1 GiB.
- Recent history retains up to 12 downloads per account. You can delete saved downloads from the page.

Playlist URLs do not queue an entire playlist. The server needs Internet access to download the video. Only convert content you have permission to download; unavailable or restricted videos may fail.

## Administration and data

Owners control service **Visibility** in Service Store: all signed-in members, or owners and administrators with this service's permission. Private downloads remain account-scoped in either mode.

The installed service stores its database in `instance/tubeaudio.sqlite3`, results in `instance/downloads/` and temporary conversion files in `instance/staging/`. These are covered by the manifest's `instance/` backup path. Removing the service deletes files inside its installation directory.

Run the workspace from its root with `.venv/bin/python server.py`.
