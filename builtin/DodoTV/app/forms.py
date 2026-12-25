"""WTForms definitions for authentication and admin workflows."""
from __future__ import annotations

from datetime import datetime
from math import isfinite

from dodo.web import WebForm
from wtforms import FileField
from wtforms import (
    BooleanField,
    FloatField,
    IntegerField,
    RadioField,
    SelectField,
    SelectMultipleField,
    StringField,
    TextAreaField,
)
from wtforms.validators import (
    DataRequired,
    InputRequired,
    Length,
    NumberRange,
    Optional,
    Regexp,
    ValidationError,
)

AGE_RATINGS = [
    ("G", "G — General audiences"),
    ("PG", "PG — Parental guidance"),
    ("PG-13", "PG-13 — Parents strongly cautioned"),
    ("R", "R — Restricted"),
    ("NC-17", "NC-17 — Adults only"),
    ("TV-Y", "TV-Y — All children"),
    ("TV-G", "TV-G — General audience"),
    ("TV-PG", "TV-PG — Parental guidance"),
    ("TV-14", "TV-14 — Parents strongly cautioned"),
    ("TV-MA", "TV-MA — Mature audience"),
    ("NR", "NR — Not rated"),
]

SUBTITLE_LANGUAGES = [
    ("et", "Estonian"),
    ("en", "English"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("de", "German"),
    ("pt", "Portuguese"),
    ("it", "Italian"),
    ("nl", "Dutch"),
    ("pl", "Polish"),
    ("sv", "Swedish"),
    ("tr", "Turkish"),
    ("ru", "Russian"),
    ("ar", "Arabic"),
    ("hi", "Hindi"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("zh", "Chinese"),
]

class YouTubeForm(WebForm):
    youtube_url = StringField("YouTube video URL", validators=[Optional(), Length(max=2048)])
    youtube_thumbnail = BooleanField("Download the YouTube thumbnail", default=True)
    youtube_subtitles = SelectField("Subtitle languages", choices=[
        ("none", "No subtitles"), ("selected", "Selected languages"), ("all", "All available languages"),
    ], default="none")
    youtube_languages = StringField("Language codes", validators=[Length(max=200)])
    youtube_subtitle_source = SelectField("Subtitle source", choices=[
        ("manual", "Manually added"), ("auto", "Automatic"), ("both", "Both (prefer manually added)"),
    ], default="both")

    def validate_youtube_url(self, field):
        if not field.data:
            return
        from .utils.youtube import youtube_url
        from .utils.media import MediaError
        try:
            field.data = youtube_url(field.data)
        except MediaError as exc:
            raise ValidationError(str(exc)) from None
        if self.video.data:
            raise ValidationError("Choose a video upload or a YouTube URL, not both.")

    def validate_youtube_languages(self, field):
        if self.youtube_url.data and self.youtube_subtitles.data == "selected":
            codes = [code.strip() for code in (field.data or "").split(",")]
            import re
            if not codes or any(not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", code) for code in codes):
                raise ValidationError("Enter comma-separated language codes, such as et, en, de.")


class YouTubeSubtitlesForm(YouTubeForm):
    youtube_url = StringField("YouTube video URL", validators=[DataRequired(), Length(max=2048)])
    youtube_subtitles = SelectField("Subtitle languages", choices=[
        ("selected", "Selected languages"), ("all", "All available languages"),
    ], default="selected")

    def validate_youtube_url(self, field):
        from .utils.youtube import youtube_url
        from .utils.media import MediaError
        try:
            field.data = youtube_url(field.data)
        except MediaError as exc:
            raise ValidationError(str(exc)) from None


class MovieForm(YouTubeForm):
    torrent_job = StringField("Torrent import", validators=[Optional(), Length(max=32)])

    def validate_torrent_job(self, field):
        validate_torrent_source(self, field)

    title = StringField("Title", validators=[DataRequired(), Length(max=255)])
    creator = StringField("Creator or production company", validators=[Optional(), Length(max=255)])
    description = TextAreaField("Description", validators=[Optional(), Length(max=8000)])
    release_year = IntegerField(
        "Release year",
        validators=[Optional(), NumberRange(min=1888, max=2100)],
    )
    age_rating = SelectField("Age rating", choices=AGE_RATINGS, default="PG-13")
    runtime = IntegerField(
        "Runtime (minutes)", validators=[Optional(), NumberRange(min=0, max=1440)]
    )
    genre_ids = SelectMultipleField("Genres", coerce=int, validators=[Optional()])
    featured = BooleanField("Feature on the homepage")
    published = BooleanField("Publish")
    video = FileField("Movie video")
    trailer = FileField("Trailer video")
    thumbnail = FileField("Poster / thumbnail")


class ShowForm(WebForm):
    title = StringField("Show title", validators=[DataRequired(), Length(max=255)])
    creator = StringField("Creator or production company", validators=[Optional(), Length(max=255)])
    description = TextAreaField("Show description", validators=[Optional(), Length(max=8000)])
    release_year = IntegerField(
        "Release year", validators=[Optional(), NumberRange(min=1888, max=2100)]
    )
    age_rating = SelectField("Age rating", choices=AGE_RATINGS, default="TV-14")
    genre_ids = SelectMultipleField("Genres", coerce=int, validators=[Optional()])
    featured = BooleanField("Feature on the homepage")
    published = BooleanField("Publish")
    trailer = FileField("Trailer video")
    thumbnail = FileField("Poster / thumbnail")


class SeasonForm(WebForm):
    number = IntegerField("Season number", validators=[Optional(), NumberRange(min=0, max=99)])
    title = StringField("Season title", validators=[Optional(), Length(max=255)])
    description = TextAreaField("Season description", validators=[Optional(), Length(max=4000)])

    def validate_number(self, field):
        if field.data is None:
            raise ValidationError("Season number is required.")
        if field.data < 0 or field.data > 99:
            raise ValidationError("Season number must be between 0 and 99.")


class EpisodeForm(YouTubeForm):
    torrent_job = StringField("Torrent import", validators=[Optional(), Length(max=32)])

    def validate_torrent_job(self, field):
        validate_torrent_source(self, field)

    season_id = SelectField("Season", coerce=int, validators=[DataRequired()])
    number = IntegerField("Episode number", validators=[DataRequired(), NumberRange(min=1, max=999)])
    title = StringField("Episode title", validators=[DataRequired(), Length(max=255)])
    description = TextAreaField("Episode description", validators=[Optional(), Length(max=8000)])
    runtime = IntegerField(
        "Runtime (minutes)", validators=[Optional(), NumberRange(min=0, max=1440)]
    )
    published = BooleanField("Publish episode")
    video = FileField("Episode video")
    thumbnail = FileField("Custom thumbnail")


class BulkUploadForm(WebForm):
    publish = BooleanField("Publish uploaded episodes")


class BulkApplyForm(WebForm):
    target = RadioField(
        "Apply to",
        choices=[
            ("show", "Only the show"),
            ("all", "All episodes"),
            ("selected", "Selected episodes"),
        ],
        default="all",
        validators=[DataRequired()],
    )
    episode_ids = StringField("Selected episode IDs", validators=[Optional()])
    copy_description = BooleanField("Copy the show description to episodes")
    copy_age_rating = BooleanField("Copy the age rating")
    copy_published = BooleanField("Copy the published status")
    description = TextAreaField("Show description", validators=[Optional(), Length(max=8000)])
    age_rating = SelectField("Age rating", choices=AGE_RATINGS, default="TV-14")
    published = BooleanField("Published")


class SubtitleTimingForm(WebForm):
    seconds = FloatField("Default subtitle timing (seconds)", default=0,
                         validators=[InputRequired(), NumberRange(min=-3600, max=3600)])

    def validate_seconds(self, field):
        if field.data is None or not isfinite(field.data):
            raise ValidationError("Enter a finite number of seconds between -3600 and 3600.")


class SubtitleForm(WebForm):
    language = StringField(
        "Language code",
        validators=[
            DataRequired(),
            Length(min=2, max=16),
            Regexp(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$", message="Use a language code such as en or pt-BR."),
        ],
    )
    label = StringField("Display name", validators=[DataRequired(), Length(max=96)])
    file = FileField("Subtitle file (VTT, SRT, ASS, SSA)")
    is_default = BooleanField("Default subtitle track")


class SettingsForm(WebForm):
    site_name = StringField("Site name", validators=[DataRequired(), Length(max=80)])
    tagline = StringField("Tagline", validators=[Optional(), Length(max=160)])
    footer_note = StringField("Footer note", validators=[Optional(), Length(max=255)])
    allow_registration = BooleanField("Allow new Dodo TV profiles")


def default_year() -> int:
    return datetime.now().year


def validate_torrent_source(form, field):
    if not field.data:
        return
    from dodo.web import current_app, request
    if form.video.data or form.youtube_url.data:
        raise ValidationError("Choose one video source: upload, YouTube or torrent.")
    status = current_app.state['torrents'].status(field.data, request.shared_user['id'])
    if status['state'] != 'ready':
        raise ValidationError("Finish the torrent download before saving the video.")
