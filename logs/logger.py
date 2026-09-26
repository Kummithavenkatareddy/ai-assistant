import os
import logging
from logging.handlers import RotatingFileHandler

# Define logs directory and file
LOG_DIR = os.path.dirname(os.path.abspath(__file__))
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

# Stream Handler (Console) - Logs INFO and above
console_handler = logging.StreamHandler()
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

