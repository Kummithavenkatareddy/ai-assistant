"""Canonical Filesystem Capability Package (Phase 9R-C8)."""

from capabilities.filesystem.capability import get_filesystem_capability
from capabilities.filesystem.path_sanitizer import PathSanitizer, get_path_sanitizer, PathTraversalError, ForbiddenPathError
from capabilities.filesystem.tools import FileListTool, FileReadTool, FileWriteTool, FileCreateTool, FileMoveTool, FileDeleteTool
from capabilities.filesystem.verification import FilesystemVerifier

__all__ = [
    "get_filesystem_capability",
    "PathSanitizer", "get_path_sanitizer", "PathTraversalError", "ForbiddenPathError",
    "FileListTool", "FileReadTool", "FileWriteTool", "FileCreateTool", "FileMoveTool", "FileDeleteTool",
    "FilesystemVerifier",
]
