# Dodo TV

Dodo TV runs inside [DodoStack](../../README.md). Open [Dodo TV](http://dodotv.localhost:8000) to browse published titles. Sign in with your shared DodoStack account to rate titles and save playback progress and history.

## Service Store guide

Install this bundled service through **Admin → Service Store** as a workspace owner, then open it from the workspace or its administration tab. Use **Read guide** on its store card to view this README before installation. After installation, the guide shows the installed version, including while the service is disabled.

Owners can expand **Visibility** to choose **All members** or **Admins only**. The latter permits owners and administrators explicitly granted this service's permission. Save to apply the choice through a workspace restart. Service visibility and permissions for individual records or administrative actions are separate checks.

Configuration and personal data belong in the installed `services/` copy. Install updates through Service Store so declared data paths are preserved; editing bundled source alone does not update a running installation.

## Using the service

Open **Admin → Dodo TV** in the workspace to manage movies, shows, episodes, subtitles, uploads, publishing, and service profiles. Account roles and passwords are managed under **Admin → Accounts**. The Dodo TV profile policy is in the studio settings.

By default, the database is `instance/dodotv.db` and media lives under `uploads/` in this directory. Copy `.env.example` to `.env` to configure storage, FFmpeg, or upload limits. Dodo TV uses FFmpeg and FFprobe to validate videos and generate preview frames. Run `.venv/bin/python server.py seed-tv-demo` from the project root to generate a demo catalog.

Use the **Creator or production company** field when adding or editing a movie or TV show. The credit appears on the title’s detail page.

Studio actions such as publishing episodes and saving movies preserve the page's scroll position when returning to the same page. In the watch player's **Subtitles** menu, adjust text size/color or reset the style; the preference is remembered in the browser. Captions move above visible playback controls and overlapping overlays. On the home page, each **Continue watching** card has a remove button. Removing a card keeps its playback position and watch history; watching the title again returns it to the list.

For out-of-sync captions, use **Subtitles → Default subtitle timing** on a movie or episode's edit page to set its default offset for all viewers and tracks. Positive seconds show captions later, negative seconds earlier; 0 restores the subtitle file's timing. During playback, **Subtitles → Timing (seconds)** adjusts the timing immediately, with earlier/later buttons in 0.5-second steps. This override is remembered for that account and video in the current browser and leaves the shared default unchanged. **Use video default** removes the personal override. Offsets range from −3600 to +3600 seconds; subtitle files remain unchanged.

MKV, AVI, MOV, WebM and OGV uploads are converted to MP4 with AAC stereo audio for browser playback. Compatible 8-bit H.264 video is copied without re-encoding; other video codecs and pixel formats are converted to H.264/yuv420p. MP4/M4V uploads with incompatible codecs are converted too. Conversion requires FFmpeg and may take several minutes; `VIDEO_CONVERSION_TIMEOUT` defaults to 7200 seconds. Previously uploaded videos keep their original files; replace a video through its edit form to apply conversion.

Studio uploads show separate **upload** and **processing** bars, for both ordinary forms and resumable episode uploads. Processing reports video analysis, conversion, output verification, preview generation and saving. Conversion percentages come from FFmpeg's processed media time, alongside playback speed, elapsed time and an estimated remaining time. Stages without a measurable total show activity rather than a guessed percentage; conversion remains below 100% until the result is validated and saved. Progress endpoints require DodoTV administration, CSRF for creation and the originating shared account. Ordinary form progress is transient; background episode jobs still survive restarts and restart processing from the beginning. Apply bundled-source changes to an installed service through **Service Store → Updates**.

### Standalone converter

From the repository root:

```sh
.venv/bin/python builtin/DodoTV/converter /path/to/video.mkv
.venv/bin/python builtin/DodoTV/converter /path/to/video.avi -o /path/to/ready.mp4
```

Inside this service directory, the equivalent is `python converter video.mkv`.
The default output is `video-converted.mp4`, next to the original. The input
is retained and existing output files are never overwritten. The utility has
no application or database imports and needs only Python, FFmpeg and FFprobe.
It accepts local video formats supported by the installed FFmpeg, including
MKV, MP4, MOV, AVI, WebM, WMV, FLV, MPEG/TS and OGV. It selects the main video
stream and first audio track, ignores attached cover art, converts audio to
AAC stereo, uses fast-start MP4 and copies compatible H.264 video. Embedded
subtitles and additional audio tracks are not included; upload subtitles
separately. Unsupported codecs or damaged inputs can still fail.

The terminal shows actual conversion progress, speed and estimated remaining
time. `--threads N` (default 2) and `--timeout SECONDS` (default 7200) control
resources; `FFMPEG_BINARY` and `FFPROBE_BINARY` select binaries. Temporary
output is removed after failure or Ctrl+C. A validated output is published
atomically. Run isolated converter checks with
`.venv/bin/python -m unittest checks.test_dodotv_converter -v`
and progress presentation checks with
`node --test checks/test_dodotv_processing_progress.cjs`.

On a show's edit page, choose **Bulk upload episodes** to add up to 20 episodes. Each row has its own season number, episode number, title and video file. Missing seasons are created automatically (season 0 is for specials). Existing episode numbers cannot be overwritten.

With JavaScript enabled, videos transfer one at a time in resumable 1 MiB chunks. `MAX_UPLOAD_MB` limits each video, rather than the combined batch. The server processes each uploaded video in the background with one worker, so long conversions do not hold a browser request open. Completed episodes are kept when another row fails. Keep the tab open to send later episodes; processing already started on the server continues if the tab closes. Queued or interrupted processing resumes after a server restart. After a connection failure, click **Upload episodes** again; after a page reload, select the same files and enter the same episode details to resume within the same browser session. Transfer references are stored per account in sessionStorage; file contents stay out of browser storage. Preview-generation failures only produce a warning. Incomplete/failed staging files expire after two days, and completed transfer metadata after seven days; saved episodes are unaffected. Without JavaScript, the native form still sends and commits or rolls back the whole batch together, subject to the total request limit.

`FFMPEG_THREADS` defaults to 2 for video decoding, encoding and filters. MKV conversion and preview generation need spare disk space in addition to the staged original video; processing one episode at a time reduces peak usage. Upload errors distinguish storage problems, missing tools, timeouts and a killed conversion process. Request/upload references can be matched to safe server diagnostics without exposing filenames or raw FFmpeg output. Run the isolated upload/audio/recovery regressions with `.venv/bin/python -m unittest checks.test_dodotv_uploads -v`.

Movie and episode forms also have **Import from YouTube**. Enter an individual video URL instead of choosing a video file, choose whether to download its thumbnail, and select no subtitles, specific language codes (for example `et, en`), or all available languages. Captions can be manually added, automatic, or both; manual captions take priority when both exist in the same language. An uploaded poster takes priority over the YouTube thumbnail. Save the form and keep the tab open until the download and preview generation finish. Importing into an existing title replaces its video and subtitles.

Movie and episode forms include **Import from torrent**. Paste a **magnet link** or choose a **.torrent file** (up to 4 MiB), then click **Show files**. Choose one supported video from the file list and click **Download selected video**. The download runs in the background and shows transferred bytes, speed and peer count. After it finishes, **save the form** to validate the video, convert it when needed and generate previews. Choose one video source per save: a local upload, YouTube or torrent. Existing artwork and uploaded subtitles are preserved; embedded subtitles use the usual extraction prompt. Other torrent files remain unselected, though shared boundary pieces may be transferred into a temporary partfile. HTTP web seeds are not used.

On Python versions below 3.14, torrent support installs `libtorrent` from this service's requirements. Python 3.14 and newer skip this dependency so ordinary DodoTV installation and updates can succeed; torrent operations still require a compatible native `libtorrent` module. Update an installed copy through **Service Store → Updates**; for a manually managed copy, run `.venv/bin/python -m pip install -r services/DodoTV/requirements.txt` from the workspace root and restart. JavaScript is required for torrent inspection and file selection. Downloads require available peers. Refreshing the same form in the same browser tab restores its account-scoped import reference. `TORRENT_METADATA_TIMEOUT` defaults to 180 seconds and `TORRENT_DOWNLOAD_TIMEOUT` to 21600 seconds (six hours); `MAX_UPLOAD_MB` limits the selected video. File selection expires after 30 minutes. At most two imports per account and four per service can be staged at once. **Discard import** cancels a download and releases its temporary files. Abandoned imports expire after 24 hours when another import is started; a server restart clears unfinished torrent staging. Saved catalog videos are unaffected.

**Ubuntu / Python 3.14:** `No matching distribution found for libtorrent` means pip found no build compatible with the selected interpreter, platform and package index. The current PyPI release provides CPython wheels through Python 3.13, not 3.14. After updating the bundled source containing the requirement marker, retry the service update; local uploads, playback and YouTube import remain available without libtorrent. To use torrents, run DodoStack in a Python 3.13 virtual environment with its workspace and DodoTV requirements installed, or provide a libtorrent build compiled for the exact Python interpreter in use. Stop DodoStack before switching its virtual environment, preserve the old environment for rollback, and leave instance data, service data and configuration in place. Do not copy native extension files from another Python version. Ubuntu's `python3-libtorrent` is built for the distribution's supported Python version; installing it with apt does not make it compatible with an unrelated Python 3.14 virtual environment. Verify support using `.venv/bin/python -c "import libtorrent; print(libtorrent.__version__)"`, then restart.

Torrent regressions use temporary storage, stubbed downloads and an optional real libtorrent transfer between loopback-only peers, with public discovery disabled: `.venv/bin/python -m unittest checks.test_dodotv_torrents -v`. Client checks: `node --test checks/test_dodotv_torrents.cjs`.

Select **Keep sharing with peers after saving** to continue offering downloaded pieces after the import is saved. Sharing is off by default. **Uploads & Media → Torrent sharing** lists your saved torrent imports with **Start sharing** and **Stop sharing** actions. These actions can be repeated; sharing preferences survive server restarts. Up to 16 torrents can be shared simultaneously. Only the selected video's available pieces (including retained boundary pieces) are shared; missing files are not downloaded while sharing. The original torrent data and metadata remain under `uploads/torrent_seeds/`, separately from converted catalog media, even while sharing is stopped or catalog content is deleted. This uses additional disk space and is included in backups. Normal orphan cleanup preserves these files so sharing can be resumed later.

Each sharing entry offers **Copy magnet** and **Download .torrent**, plus its info hash for comparison with another client. Saved metadata preserves the original torrent identity and tracker URLs; renaming local staging files does not create a new swarm. Public peer addresses discovered during import are retained as connection hints, and restarting sharing requests fresh tracker/DHT discovery. The page distinguishes current connections, known peers and tracker-reported seed/downloader counts when available. A finished peer may have no live connections to other seeds because neither needs data; discovery and network reachability can also affect the counts.

Expand **Remove torrent and original data**, check the deletion confirmation and submit to permanently remove the sharing entry and its retained source video, metadata and partial pieces. Sharing stops before files are removed. The separately imported DodoTV video, subtitles and previews remain intact. Removal requires the importing account's DodoTV administration access; copying metadata and changing sharing have the same account boundary.

To add captions later, open a movie or episode's edit page and use **Subtitles → Add subtitles from YouTube**. Enter the matching YouTube video URL, select languages and manually added or automatic captions, then choose **Download subtitles**. This downloads only captions and preserves the video, artwork and existing subtitle tracks. Languages already present are skipped; delete a track first to replace it. Use the same video version to match subtitle timing. Subtitle-only downloads require yt-dlp but do not require FFmpeg.

Manual subtitle uploads accept UTF-8 **VTT, SRT, ASS and SSA** files for movies, episodes and movie/show trailers. SRT/ASS/SSA files are converted automatically with FFmpeg to WebVTT for browser playback; no manual conversion is needed. Timing and text are preserved, while advanced ASS/SSA placement, fonts and effects may be simplified. VTT uploads need no conversion. `MAX_SUBTITLE_MB` applies to both the uploaded file and converted output.

YouTube imports use yt-dlp from the workspace requirements and require FFmpeg and FFprobe. Imported videos, images and WebVTT subtitles go through the same validation and storage as uploaded files. Videos requiring YouTube sign-in are not supported. The isolated import regressions run from the repository root with `.venv/bin/python -m unittest discover -s checks -p test_dodotv_youtube.py -v`.
