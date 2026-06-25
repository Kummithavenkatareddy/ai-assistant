"""
Thread-local request context for correlation IDs.
Allows propagating a unique request_id across the pipeline.
"""

import threading
import uuid
from contextlib import contextmanager
from typing import Optional

_local = threading.local()

def generate_request_id() -> str:
    """Generate a short 8-character request/correlation ID."""
    return str(uuid.uuid4())[:8]

def set_request_id(request_id: Optional[str]) -> None:
    """Set the request ID for the current thread."""
    _local.request_id = request_id

def get_request_id() -> Optional[str]:
    """Get the request ID for the current thread."""
    return getattr(_local, "request_id", None)

@contextmanager
def request_scope(request_id: Optional[str] = None):
    """Context manager to establish a request scope."""
    old_id = get_request_id()
    if request_id is None:
        request_id = old_id or generate_request_id()
    set_request_id(request_id)
    try:
        yield request_id
    finally:
        set_request_id(old_id)
