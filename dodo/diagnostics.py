"""Server-side diagnostics with no request data in exception traces."""
from contextvars import ContextVar
from copy import copy
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import stat
import sys
import threading
import traceback


request_id = ContextVar("dodo_request_id", default="-")


class DiagnosticFormatter(logging.Formatter):
    def __init__(self, debug):
        super().__init__("%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s %(message)s")
        self.debug = debug

    def format(self, record):
        # Each handler chooses its own trace detail; never reuse cached text.
        record = copy(record)
        record.exc_text = None
        record.request_id = request_id.get()
        return super().format(record)

    def formatException(self, exc_info):
        kind, _, trace = exc_info
        frames = []
        if self.debug:
            for frame, line in traceback.walk_tb(trace):
                code = frame.f_code
                frames.append(f"  {code.co_filename}:{line} in {code.co_name}")
        # Exception messages can contain input values, URLs, or SQL parameters.
        codes = ''
        if isinstance(exc_info[1], OSError):
            for name in ('errno', 'winerror'):
                value = getattr(exc_info[1], name, None)
                if type(value) is int:
                    codes += f' {name}={value}'
        frames.append(f"{kind.__module__}.{kind.__qualname__}{codes}")
        return "\n".join(frames)


class ErrorFileHandler(RotatingFileHandler):
    """Bounded private logs; never write to a substituted log file."""

    def _open(self):
        flags = os.O_WRONLY | os.O_APPEND | getattr(os, 'O_BINARY', 0)
        nofollow = getattr(os, 'O_NOFOLLOW', None)
        previous = None
        if nofollow is not None:
            descriptor = os.open(self.baseFilename, flags | os.O_CREAT | nofollow, 0o600)
        else:
            # Windows lacks O_NOFOLLOW. Create exclusively, or verify an existing
            # file before and after opening; do not write until checks succeed.
            try:
                previous = os.lstat(self.baseFilename)
            except FileNotFoundError:
                descriptor = os.open(self.baseFilename, flags | os.O_CREAT | os.O_EXCL, 0o600)
            else:
                self._validate_file(previous)
                descriptor = os.open(self.baseFilename, flags)
        try:
            info = os.fstat(descriptor)
            self._validate_file(info)
            if nofollow is None:
                current = os.lstat(self.baseFilename)
                self._validate_file(current)
                if not os.path.samestat(info, current) or (
                    previous is not None and not os.path.samestat(previous, info)
                ):
                    raise OSError('Log file changed while opening')
            if hasattr(os, 'fchmod'):
                os.fchmod(descriptor, 0o600)
            return os.fdopen(descriptor, 'a', encoding='utf-8')
        except BaseException:
            os.close(descriptor)
            raise

    @staticmethod
    def _validate_file(info):
        # Reject Windows reparse points as well as symlinks and hard links.
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)):
            raise OSError('Invalid log file')

    def handleError(self, record):
        # Logging failure must neither interrupt a response nor print record data.
        try:
            sys.stderr.write('DodoStack could not write its error log. Check storage and permissions.\n')
        except (OSError, ValueError):
            pass


def uncaught_exception(kind, value, trace):
    if issubclass(kind, KeyboardInterrupt):
        sys.__excepthook__(kind, value, trace)
        return
    logging.getLogger('dodo.server').error('Unhandled server error', exc_info=(kind, value, trace))


def uncaught_thread_exception(args):
    if args.exc_type is not SystemExit:
        logging.getLogger('dodo.server').error('Unhandled background worker error',
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def configure_logging(debug, *, root=None, supervisor=False):
    handler = logging.StreamHandler()
    handler.setFormatter(DiagnosticFormatter(debug))
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    directory = Path(root) / 'error_logs' if root is not None else Path(__file__).resolve().parents[1] / 'error_logs'
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        if (directory.is_symlink() or getattr(directory.lstat(), 'st_file_attributes', 0) & 0x400
                or not directory.is_dir()):
            raise OSError('Invalid log directory')
        directory.chmod(0o700)
        # The supervisor and application have separate rotation streams.
        file_handler = ErrorFileHandler(directory / ('supervisor.log' if supervisor else 'server.log'),
            maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
        file_handler.setLevel(logging.ERROR)
        file_handler.setFormatter(DiagnosticFormatter(debug=True))
        logging.getLogger().addHandler(file_handler)
    except OSError:
        logging.getLogger('dodo.server').warning('Error log unavailable. Check error_logs storage and permissions.')
    sys.excepthook = uncaught_exception
    threading.excepthook = uncaught_thread_exception
    for name in ("dodo", "services"):
        logging.getLogger(name).setLevel(logging.DEBUG if debug else logging.INFO)
