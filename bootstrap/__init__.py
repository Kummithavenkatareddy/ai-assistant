"""Application Composition Root for Sam V2.

Owns construction and wiring of all canonical runtime singletons
in strict dependency order without duplicate authority.
"""
from bootstrap.composition import AppRuntime, build_runtime, get_runtime, set_runtime, reset_runtime

__all__ = [
    "AppRuntime",
    "build_runtime",
    "get_runtime",
    "set_runtime",
    "reset_runtime",
]
