import os
import logging
from logging.handlers import RotatingFileHandler

# Define logs directory and file
def get_canonical_log_dir() -> str:
    """Resolves authoritative log directory prioritizing SAM_LOG_DIR, SAM_DATA_DIR/logs, or local logs/."""
    if os.environ.get("SAM_LOG_DIR"):
        return os.path.abspath(os.environ["SAM_LOG_DIR"])
    if os.environ.get("SAM_DATA_DIR"):
        return os.path.abspath(os.path.join(os.environ["SAM_DATA_DIR"], "logs"))
    return os.path.abspath(os.path.dirname(os.path.abspath(__file__)))

LOG_DIR = get_canonical_log_dir()
LOG_FILE = os.path.join(LOG_DIR, "sam.log")

# Ensure the logs directory exists
os.makedirs(LOG_DIR, exist_ok=True)

# Create a logger
logger = logging.getLogger("sam")
logger.setLevel(logging.DEBUG)  # Capture everything up to DEBUG

class RequestIdFilter(logging.Filter):
    def filter(self, record):
        try:
            from core.request_context import get_request_id
            rid = get_request_id()
            record.request_id = rid if rid else "-"
        except Exception:
            record.request_id = "-"
        return True

logger.addFilter(RequestIdFilter())

# Formatter
formatter = logging.Formatter(
    "%(asctime)s [%(levelname)s] [%(request_id)s] (%(filename)s:%(lineno)d): %(message)s"
)

class SafeStreamHandler(logging.StreamHandler):
    """StreamHandler that degrades safely when captured streams close during teardown."""

    def emit(self, record):
        stream = self.stream
        if stream is not None and getattr(stream, "closed", False):
            import sys
            fallback = getattr(sys, "stderr", None)
            if fallback is None or getattr(fallback, "closed", False):
                return
            self.stream = fallback
        try:
            super().emit(record)
        except ValueError:
            # Raised if stream closes concurrently inside another thread's teardown
            return


# Stream Handler (Console) - Logs INFO and above
console_handler = SafeStreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(formatter)

class SafeRotatingFileHandler(RotatingFileHandler):
    """
    Windows-safe RotatingFileHandler that handles file lock contention during rollover.
    On Windows, when another thread or process has an open handle to the log file,
    os.rename() raises PermissionError [WinError 32]. SafeRotatingFileHandler safely catches
    this and keeps logging rather than crashing or flooding stderr.
    """
    def doRollover(self):
        try:
            super().doRollover()
        except (PermissionError, OSError):
            if self.stream is None or self.stream.closed:
                try:
                    self.stream = self._open()
                except Exception:
                    pass

# Rotating File Handler - Logs DEBUG and above, rotating at 10MB
file_handler = SafeRotatingFileHandler(
    LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
)
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(formatter)

# Add handlers to the logger
logger.addHandler(console_handler)
logger.addHandler(file_handler)

