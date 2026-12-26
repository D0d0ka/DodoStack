"""Private YouTube-to-MP3 conversion for DodoStack accounts."""
from datetime import datetime
from pathlib import Path
import re
import secrets
import shutil
from threading import Lock
import time
from urllib.parse import parse_qs, urlsplit

from dodo.storage import SQLiteStore
from dodo.web import (
    WebApplication,
    abort,
    admin_only,
    current_user,
    flash,
    get_flashed_messages,
    redirect,
    render_template,
    request,
    require_login,
    send_file,
    url_for,
    verify_form_token,
)


app = WebApplication(__name__)
DATABASE = Path(app.instance_path) / "tubeaudio.sqlite3"
DOWNLOADS = Path(app.instance_path) / "downloads"
STAGING = Path(app.instance_path) / "staging"
MAX_URL_LENGTH = 2048
DEFAULT_MAX_DOWNLOADS = 12
DEFAULT_MAX_MEDIA_MB = 1024
DEFAULT_MAX_DURATION_MINUTES = 180
LIMIT_BOUNDS = {
    "max_downloads": (1, 100),
    "max_media_mb": (1, 4096),
    "max_duration_minutes": (1, 720),
}
FORMATS = {
    "audio": {"128": "128", "192": "192", "320": "320"},
    "video": {"360": "360", "720": "720", "1080": "1080"},
}
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
FILENAME_TEXT = re.compile(r"[^A-Za-z0-9._ -]+")
CONVERSION_LOCK = Lock()


class ConversionError(RuntimeError):
    pass


app.admin_tab(
    "TubeAudio",
    "/settings",
    endpoints=("admin_settings",),
    assets=("static",),
)

store = SQLiteStore(
    DATABASE,
    migrations=(
        (
            "CREATE TABLE downloads ("
            "id TEXT PRIMARY KEY,"
            "account_id INTEGER NOT NULL,"
            "video_id TEXT NOT NULL,"
            "title TEXT NOT NULL,"
            "file_name TEXT NOT NULL,"
            "size INTEGER NOT NULL,"
            "created INTEGER NOT NULL"
            ")",
            "CREATE INDEX downloads_account_created "
            "ON downloads(account_id, created DESC)",
        ),
        (
            "ALTER TABLE downloads "
            "ADD COLUMN media_type TEXT NOT NULL DEFAULT 'audio'",
            "ALTER TABLE downloads "
            "ADD COLUMN quality TEXT NOT NULL DEFAULT '192'",
        ),
        (
            "CREATE TABLE settings ("
            "id INTEGER PRIMARY KEY CHECK (id=1),"
            "max_downloads INTEGER NOT NULL,"
            "max_media_mb INTEGER NOT NULL,"
            "max_duration_minutes INTEGER NOT NULL"
            ")",
            "INSERT INTO settings"
            "(id,max_downloads,max_media_mb,max_duration_minutes) "
            f"VALUES (1,{DEFAULT_MAX_DOWNLOADS},{DEFAULT_MAX_MEDIA_MB},"
            f"{DEFAULT_MAX_DURATION_MINUTES})",
        ),
    ),
)


def normalize_youtube_url(value):
    """Return a validated video ID and canonical YouTube URL."""
    if not isinstance(value, str):
        raise ValueError("Enter a YouTube video URL.")
    value = value.strip()
    if not value or len(value) > MAX_URL_LENGTH:
        raise ValueError("Enter a valid YouTube video URL.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Enter a valid YouTube video URL.") from None
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username
        or parsed.password
        or port is not None
    ):
        raise ValueError("Enter a valid YouTube video URL.")

    video_id = ""
    if host in {"youtu.be", "www.youtu.be"}:
        pieces = [piece for piece in parsed.path.split("/") if piece]
        if len(pieces) == 1:
            video_id = pieces[0]
    elif host in {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    }:
        if parsed.path == "/watch":
            values = parse_qs(parsed.query).get("v", [])
            if len(values) == 1:
                video_id = values[0]
        else:
            pieces = [piece for piece in parsed.path.split("/") if piece]
            if len(pieces) == 2 and pieces[0] in {"shorts", "embed", "live"}:
                video_id = pieces[1]
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError("Use an individual YouTube video link, not a playlist or channel.")
    return video_id, f"https://www.youtube.com/watch?v={video_id}"


def safe_download_name(title, video_id, media_type):
    text = " ".join((title or "").split())
    text = FILENAME_TEXT.sub("", text).strip(" .-_")
    if not text:
        text = f"youtube-{media_type}-{video_id}"
    extension = "mp3" if media_type == "audio" else "mp4"
    return text[:120].rstrip(" .-_") + "." + extension


def conversion_settings(media_type, quality):
    if media_type not in FORMATS or quality not in FORMATS[media_type]:
        raise ValueError("Choose a supported format and quality.")
    if media_type == "audio":
        return (
            "bestaudio/best",
            [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": quality,
                }
            ],
            "mp3",
        )
    height = int(quality)
    return (
        (
            f"bestvideo[ext=mp4][height<={height}]+bestaudio[ext=m4a]/"
            f"best[ext=mp4][height<={height}]/best[height<={height}]"
        ),
        [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
        "mp4",
    )


def current_settings():
    with store.transaction() as db:
        row = db.execute(
            "SELECT max_downloads,max_media_mb,max_duration_minutes "
            "FROM settings WHERE id=1"
        ).fetchone()
    if row is None:
        raise RuntimeError("TubeAudio settings are unavailable.")
    return dict(row)


def convert_video(video_url, staging, media_type, quality, limits):
    """Download one video and return its metadata and converted media."""
    try:
        import yt_dlp
    except ImportError:
        raise ConversionError("The audio downloader is unavailable.") from None

    def length_limit(info):
        if info.get("is_live"):
            return "Live streams are not supported."
        duration = info.get("duration")
        if duration and duration > limits["max_duration_minutes"] * 60:
            return "This video is longer than the configured limit."
        return None

    class QuietLogger:
        def debug(self, message):
            pass

        def warning(self, message):
            pass

        def error(self, message):
            pass

    format_selector, postprocessors, extension = conversion_settings(
        media_type, quality
    )
    options = {
        "format": format_selector,
        "outtmpl": str(staging / "%(id)s.%(ext)s"),
        "postprocessors": postprocessors,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "playlist_items": "1",
        "ignoreconfig": True,
        "no_warnings": True,
        "quiet": True,
        "cachedir": False,
        "plugin_dirs": [],
        "socket_timeout": 30,
        "retries": 2,
        "fragment_retries": 2,
        "concurrent_fragment_downloads": 1,
        "max_filesize": limits["max_media_mb"] * 1024 * 1024,
        "match_filter": length_limit,
        "logger": QuietLogger(),
    }
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(video_url, download=True)
    except (yt_dlp.utils.YoutubeDLError, OSError) as error:
        raise ConversionError("The video could not be converted.") from error
    outputs = list(staging.glob(f"*.{extension}"))
    if not outputs or len(outputs) != 1:
        raise ConversionError("No media output was produced.")
    output = outputs[0]
    size = output.stat().st_size
    if not 128 <= size <= limits["max_media_mb"] * 1024 * 1024:
        raise ConversionError("The generated media is empty or too large.")
    return info, output


def history(limit):
    with store.transaction() as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT id, video_id, title, size, created, media_type, quality "
                "FROM downloads WHERE account_id=? "
                "ORDER BY created DESC, id DESC LIMIT ?",
                (current_user.id, limit),
            ).fetchall()
        ]


def _download_path(file_name):
    base = DOWNLOADS.resolve()
    path = (base / file_name).resolve()
    if base not in path.parents:
        abort(404)
    return path


def _remove_file(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        app.logger.warning("Could not remove an expired TubeAudio file")


def _prune_history(account_id, limit):
    expired = []
    with store.transaction() as db:
        rows = db.execute(
            "SELECT id, file_name FROM downloads "
            "WHERE account_id=? ORDER BY created DESC, id DESC LIMIT -1 OFFSET ?",
            (account_id, limit),
        ).fetchall()
        for row in rows:
            db.execute(
                "DELETE FROM downloads WHERE id=? AND account_id=?",
                (row["id"], account_id),
            )
            expired.append(_download_path(row["file_name"]))
    for path in expired:
        _remove_file(path)


@app.template_filter("when")
def when(timestamp):
    return datetime.fromtimestamp(int(timestamp)).strftime("%Y-%m-%d %H:%M")


@app.template_filter("size")
def readable_size(size):
    return f"{int(size) / 1024 / 1024:.1f} MB"


def render_index(url="", error="", media_type="audio", quality="192", limits=None):
    limits = limits or current_settings()
    return render_template(
        "index.html",
        url=url,
        error=error,
        downloads=history(limits["max_downloads"]),
        messages=get_flashed_messages(),
        media_type=media_type,
        quality=quality,
        limits=limits,
    )


@app.get("/")
@require_login
def index():
    return render_index()


@app.post("/convert")
@require_login
def convert():
    verify_form_token()
    submitted = request.form.get("url", "")
    media_type = request.form.get("media_type", "audio")
    quality = request.form.get("quality", "192")
    limits = current_settings()
    try:
        video_id, video_url = normalize_youtube_url(submitted)
        conversion_settings(media_type, quality)
    except ValueError as error:
        return render_index(
            url=submitted[:MAX_URL_LENGTH],
            error=str(error),
            media_type=media_type if media_type in FORMATS else "audio",
            quality=quality,
            limits=limits,
        ), 400

    if not CONVERSION_LOCK.acquire(blocking=False):
        return render_index(
            url=submitted,
            error="Another conversion is running. Wait for it to finish, then try again.",
            media_type=media_type,
            quality=quality,
            limits=limits,
        ), 429

    download_id = secrets.token_hex(16)
    staging = STAGING / download_id
    try:
        staging.mkdir(parents=True, mode=0o700, exist_ok=False)
        try:
            info, output = convert_video(
                video_url, staging, media_type, quality, limits
            )
        except (ConversionError, OSError) as error:
            app.logger.warning("TubeAudio conversion failed type=%s", type(error).__name__)
            return render_index(
                url=submitted,
                error=(
                    "The video could not be converted. Check the link and make sure "
                    "the video is public, within the configured duration and size "
                    "limits, and available in your region."
                ),
                media_type=media_type,
                quality=quality,
                limits=limits,
            ), 422

        title = str(info.get("title") or f"YouTube {media_type} {video_id}")[:300]
        download_name = safe_download_name(title, video_id, media_type)
        extension = download_name.rsplit(".", 1)[-1]
        relative = Path(str(current_user.id)) / f"{download_id}.{extension}"
        destination = _download_path(relative.as_posix())
        destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        size = output.stat().st_size
        output.replace(destination)
        with store.transaction() as db:
            db.execute(
                "INSERT INTO downloads"
                "(id,account_id,video_id,title,file_name,size,created,"
                "media_type,quality) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    download_id,
                    current_user.id,
                    video_id,
                    title,
                    relative.as_posix(),
                    size,
                    int(time.time()),
                    media_type,
                    quality,
                ),
            )
        _prune_history(current_user.id, limits["max_downloads"])
        flash(f"{download_name} is ready to download.")
        return redirect(url_for("index"), 303)
    finally:
        CONVERSION_LOCK.release()
        shutil.rmtree(staging, ignore_errors=True)


@app.get("/download/<download_id>")
@require_login
def download(download_id):
    if not re.fullmatch(r"[0-9a-f]{32}", download_id):
        abort(404)
    with store.transaction() as db:
        row = db.execute(
            "SELECT id, title, video_id, file_name, media_type "
            "FROM downloads WHERE id=? AND account_id=?",
            (download_id, current_user.id),
        ).fetchone()
    if row is None:
        abort(404)
    path = _download_path(row["file_name"])
    if not path.is_file():
        abort(404)
    response = send_file(
        path,
        mimetype="audio/mpeg" if row["media_type"] == "audio" else "video/mp4",
        as_attachment=True,
        download_name=safe_download_name(
            row["title"], row["video_id"], row["media_type"]
        ),
        conditional=True,
        etag=False,
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.post("/download/<download_id>/delete")
@require_login
def remove(download_id):
    verify_form_token()
    if not re.fullmatch(r"[0-9a-f]{32}", download_id):
        abort(404)
    with store.transaction() as db:
        row = db.execute(
            "SELECT file_name FROM downloads WHERE id=? AND account_id=?",
            (download_id, current_user.id),
        ).fetchone()
        if row is None:
            abort(404)
        path = _download_path(row["file_name"])
        try:
            path.unlink(missing_ok=True)
        except OSError:
            abort(503)
        db.execute(
            "DELETE FROM downloads WHERE id=? AND account_id=?",
            (download_id, current_user.id),
        )
    flash("Download deleted.")
    return redirect(url_for("index"), 303)


def parse_limit(form, name, label):
    raw = form.get(name, "")
    minimum, maximum = LIMIT_BOUNDS[name]
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 6:
        raise ValueError(f"{label} must be a whole number from {minimum} to {maximum}.")
    value = int(raw)
    if not minimum <= value <= maximum:
        raise ValueError(f"{label} must be from {minimum} to {maximum}.")
    return value


def admin_page(*, error="", form=None, limits=None):
    return render_template(
        "admin.html",
        error=error,
        form=form or {},
        limits=limits or current_settings(),
    )


@app.route("/settings", methods=("GET", "POST"))
@admin_only
def admin_settings():
    if request.method == "GET":
        return admin_page()

    verify_form_token()
    values = {}
    try:
        values = {
            "max_downloads": parse_limit(
                request.form, "max_downloads", "Downloads per account"
            ),
            "max_media_mb": parse_limit(
                request.form, "max_media_mb", "Maximum file size"
            ),
            "max_duration_minutes": parse_limit(
                request.form, "max_duration_minutes", "Maximum duration"
            ),
        }
    except ValueError as error:
        return admin_page(error=str(error), form=request.form), 400

    expired = []
    with store.transaction() as db:
        db.execute(
            "UPDATE settings SET max_downloads=?,max_media_mb=?,"
            "max_duration_minutes=? WHERE id=1",
            (
                values["max_downloads"],
                values["max_media_mb"],
                values["max_duration_minutes"],
            ),
        )
        accounts = db.execute(
            "SELECT DISTINCT account_id FROM downloads"
        ).fetchall()
        for account in accounts:
            account_id = account["account_id"]
            rows = db.execute(
                "SELECT id,file_name FROM downloads WHERE account_id=? "
                "ORDER BY created DESC,id DESC LIMIT -1 OFFSET ?",
                (account_id, values["max_downloads"]),
            ).fetchall()
            for row in rows:
                db.execute(
                    "DELETE FROM downloads WHERE id=? AND account_id=?",
                    (row["id"], account_id),
                )
                expired.append(_download_path(row["file_name"]))
    for path in expired:
        _remove_file(path)
    flash("TubeAudio limits saved.")
    return redirect(url_for("admin_settings"), 303)
