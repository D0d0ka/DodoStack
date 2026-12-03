# Dodo TV

Dodo TV runs inside [DodoStack](../../README.md). Open [Dodo TV](http://dodotv.localhost:8000) to browse published titles. Sign in with your shared DodoStack account to rate titles and save playback progress and history.

Open **Admin → Dodo TV** in the workspace to manage movies, shows, episodes, subtitles, uploads, publishing, and service profiles. Account roles and passwords are managed under **Admin → Accounts**. The Dodo TV profile policy is in the studio settings.

By default, the database is `instance/dodotv.db` and media lives under `uploads/` in this directory. Copy `.env.example` to `.env` to configure storage, FFmpeg, or upload limits. Dodo TV uses FFmpeg and FFprobe to validate videos and generate preview frames. Run `python server.py seed-tv-demo` from the project root to generate a demo catalog.

Use the **Creator or production company** field when adding or editing a movie or TV show. The credit appears on the title’s detail page.

MKV, AVI and MOV uploads are converted to MP4 with AAC stereo audio for browser playback. H.264 video is copied without re-encoding; other video codecs are converted to H.264. MP4/M4V uploads with incompatible codecs are converted too. Conversion requires FFmpeg and may take several minutes; `VIDEO_CONVERSION_TIMEOUT` defaults to 7200 seconds. Previously uploaded videos keep their original files; replace a video through its edit form to apply conversion.

On a show's edit page, choose **Bulk upload episodes** to add up to 20 episodes. Each row has its own season number, episode number, title and video file. Missing seasons are created automatically (season 0 is for specials). Existing episode numbers cannot be overwritten. The batch is saved together: a video or database failure rolls back the batch and removes new media. Preview-generation failures only produce a warning. The total request is limited by `MAX_UPLOAD_MB`. Run the isolated upload/audio regressions with `.venv/bin/python -m unittest discover -s subsites/DodoTV -p test_uploads.py -v`.

Movie and episode forms also have **Import from YouTube**. Enter an individual video URL instead of choosing a video file, choose whether to download its thumbnail, and select no subtitles, specific language codes (for example `et, en`), or all available languages. Captions can be manually added, automatic, or both; manual captions take priority when both exist in the same language. An uploaded poster takes priority over the YouTube thumbnail. Save the form and keep the tab open until the download and preview generation finish. Importing into an existing title replaces its video and subtitles.

To add captions later, open a movie or episode's edit page and use **Subtitles → Add subtitles from YouTube**. Enter the matching YouTube video URL, select languages and manually added or automatic captions, then choose **Download subtitles**. This downloads only captions and preserves the video, artwork and existing subtitle tracks. Languages already present are skipped; delete a track first to replace it. Use the same video version to match subtitle timing. Subtitle-only downloads require yt-dlp but do not require FFmpeg.

YouTube imports use yt-dlp from the workspace requirements and require FFmpeg and FFprobe. Imported videos, images and WebVTT subtitles go through the same validation and storage as uploaded files. Videos requiring YouTube sign-in are not supported. The isolated import regressions run from the repository root with `.venv/bin/python -m unittest discover -s tests -p test_dodotv_youtube.py -v`.
