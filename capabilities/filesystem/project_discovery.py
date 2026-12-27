"""Contextual Local Project Discovery for SAM (Phase V4-A).

Discovers valid local Git repositories from natural-language project names
without hardcoding user paths, scanning the entire machine, following symlinks
or junctions outside authorized roots, or reading secrets/unrelated documents.

All README / repository metadata inspected for disambiguation is treated as
untrusted data and never grants execution or permission authority.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from capabilities.filesystem.path_sanitizer import is_reparse_point
from logs.logger import logger

# Stopwords stripped from natural-language project references
_STOPWORDS = frozenset({
    "my", "the", "a", "an", "project", "repo", "repository", "folder",
    "directory", "codebase", "app", "application", "workspace", "local",
    "git", "of", "in", "for", "status", "check", "what", "is", "on", "me",
})

# Directories skipped during bounded traversal (caches, deps, OS internals)
_SKIP_DIRS = frozenset({
    "node_modules", ".venv", "venv", "env", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".cache", ".tox", "dist", "build", "target",
    "out", ".next", ".nuxt", ".turbo", ".gradle", ".m2", "appdata", "application data",
    "local settings", "$recycle.bin", "system volume information", "programdata",
    "windows", "program files", "program files (x86)", ".ssh", ".aws", ".gnupg",
    "database", "coverage", "htmlcov", ".git", ".hg", ".svn",
})

# Default relative development roots searched under Path.home()
_DEFAULT_DEV_ROOT_NAMES: Tuple[str, ...] = (
    "projects",
    "Projects",
    "repos",
    "source/repos",
    "workspace",
    "workspaces",
    "dev",
    "code",
    "Documents",
    "Desktop",
)

# Forbidden filename patterns never read during disambiguation
_FORBIDDEN_FILE_PATTERNS = (
    ".env", "credentials", "secret", "id_rsa", "id_ed25519", ".pem", ".key",
    "memory.db", "contacts.db", "token", "keystore",
)

MAX_README_BYTES = 4096


def normalize_project_tokens(text: str) -> List[str]:
    """Normalize a project name or NL reference into lowercase alphanumeric tokens."""
    if not text:
        return []
    # Split camelCase lightly and replace separators
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text))
    s = re.sub(r"[-_./\\:]+", " ", s.lower())
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    raw_tokens = [t for t in s.split() if t]
    meaningful = [t for t in raw_tokens if t not in _STOPWORDS]
    return meaningful if meaningful else raw_tokens


def extract_project_query_from_utterance(utterance: str) -> str:
    """Extract candidate project phrase from natural-language status queries."""
    clean = (utterance or "").strip()
    patterns = (
        r"(?:status|branch|commit|changes?|diff|files?|git|health)\s+(?:of|for|in)\s+(?:my\s+)?(.+?)(?:\s+project|\s+repo(?:sitory)?|\?|$)",
        r"(?:check|inspect|open|find)\s+(?:my\s+)?(.+?)(?:\s+project|\s+repo(?:sitory)?|\s+status|\?|$)",
        r"(?:my\s+)(.+?)(?:\s+project|\s+repo(?:sitory)?)",
    )
    for pat in patterns:
        m = re.search(pat, clean, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip(" .,!?;:\"'")
            if candidate and normalize_project_tokens(candidate):
                return candidate
    return clean


def _token_jaccard(a: Sequence[str], b: Sequence[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


def _read_readme_excerpt_safe(repo_dir: Path) -> Tuple[str, bool]:
    """Read a bounded, untrusted README title/first lines strictly for disambiguation."""
    for name in ("README.md", "README.rst", "README.txt", "readme.md"):
        p = repo_dir / name
        try:
            if not p.exists() or not p.is_file():
                continue
            if is_reparse_point(p):
                continue
            lower_n = p.name.lower()
            if any(bad in lower_n for bad in _FORBIDDEN_FILE_PATTERNS):
                continue
            # Ensure target stays inside repo_dir
            resolved = p.resolve()
            if not resolved.is_relative_to(repo_dir.resolve()):
                continue
            with open(resolved, "rb") as f:
                raw = f.read(MAX_README_BYTES)
            if b"\x00" in raw:
                return "", False
            text = raw.decode("utf-8", errors="replace").strip()
            # Keep only first 3 non-empty lines, sanitized
            lines = [ln.strip()[:160] for ln in text.splitlines() if ln.strip()][:3]
            return " | ".join(lines), True
        except Exception:
            continue
    return "", False


def _is_git_repo(directory: Path) -> bool:
    """Return True if directory contains a .git directory or gitdir file."""
    git_entry = directory / ".git"
    try:
        return git_entry.exists() and not is_reparse_point(git_entry)
    except OSError:
        return False


def _score_candidate(
    query_tokens: List[str],
    query_compact: str,
    repo_dir: Path,
    readme_excerpt: str,
    is_workspace_hint: bool = False,
    is_recent_verified: bool = False,
) -> Tuple[float, List[str]]:
    """Compute bounded normalized similarity score and human-readable match evidence."""
    name_tokens = normalize_project_tokens(repo_dir.name)
    name_compact = "".join(name_tokens)
    reasons: List[str] = []

    if not query_tokens:
        return 0.0, reasons

    q_set = set(query_tokens)
    n_set = set(name_tokens)
    overlap = q_set & n_set

    score = 0.0
    if name_compact and name_compact == query_compact:
        score = 1.0
        reasons.append("exact_normalized_name")
    elif q_set == n_set and n_set:
        score = 0.96
        reasons.append("exact_token_set")
    elif q_set.issubset(n_set) and len(q_set) >= 2:
        score = 0.85 + 0.08 * (len(q_set) / max(len(n_set), 1))
        reasons.append("all_query_tokens_in_name")
    elif overlap:
        jac = _token_jaccard(query_tokens, name_tokens)
        # Single-word overlap on a multi-word query is intentionally capped low
        # so we never silently pick a wrong repo based on one shared word!
        if len(query_tokens) == 1 and len(name_tokens) == 1:
            score = 0.92
            reasons.append("single_exact_token")
        elif len(overlap) == 1 and len(query_tokens) >= 2:
            score = min(0.55, 0.35 + 0.25 * jac)
            reasons.append("partial_single_token_overlap")
        else:
            score = 0.40 + 0.45 * jac
            reasons.append("multi_token_overlap")

    # Bounded README disambiguation (secondary untrusted signal only)
    if readme_excerpt and score > 0.0:
        readme_tokens = set(normalize_project_tokens(readme_excerpt))
        rm_overlap = q_set & readme_tokens
        if len(rm_overlap) >= min(2, len(q_set)):
            score = min(0.99, score + 0.08)
            reasons.append("readme_disambiguation_match")
    elif readme_excerpt and score == 0.0:
        readme_tokens = set(normalize_project_tokens(readme_excerpt))
        if len(q_set) >= 2 and q_set.issubset(readme_tokens):
            score = 0.62
            reasons.append("readme_only_match")

    if is_workspace_hint and score >= 0.45:
        score = min(1.0, score + 0.12)
        reasons.append("active_workspace_hint")
    if is_recent_verified and score >= 0.45:
        score = min(1.0, score + 0.06)
        reasons.append("previously_verified_location")

    return round(score, 4), reasons


@dataclass
class ProjectCandidate:
    path: str
    name: str
    score: float
    is_git_repo: bool
    reasons: List[str] = field(default_factory=list)
    readme_excerpt: str = ""
    untrusted_metadata: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "name": self.name,
            "score": self.score,
            "is_git_repo": self.is_git_repo,
            "reasons": list(self.reasons),
            "readme_excerpt": self.readme_excerpt,
            "untrusted_metadata": self.untrusted_metadata,
        }


@dataclass
class ProjectDiscoveryResult:
    status: str  # RESOLVED | AMBIGUOUS | NOT_FOUND
    query: str
    normalized_tokens: List[str]
    selected: Optional[ProjectCandidate] = None
    candidates: List[ProjectCandidate] = field(default_factory=list)
    clarification_question: Optional[str] = None
    visited_entries: int = 0
    searched_roots: List[str] = field(default_factory=list)
    timed_out: bool = False
    truncated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "query": self.query,
            "normalized_tokens": list(self.normalized_tokens),
            "selected": self.selected.to_dict() if self.selected else None,
            "candidates": [c.to_dict() for c in self.candidates],
            "clarification_question": self.clarification_question,
            "visited_entries": self.visited_entries,
            "searched_roots": list(self.searched_roots),
            "timed_out": self.timed_out,
            "truncated": self.truncated,
        }


class ProjectContextCache:
    """Session-scoped cache of verified project locations for follow-up commands (T09)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_session: Dict[str, Dict[str, Any]] = {}

    def record_verified(self, session_id: str, repo_path: str, project_name: str = "") -> None:
        p = Path(repo_path).resolve()
        if not p.exists() or not p.is_dir():
            return
        with self._lock:
            self._by_session[session_id or "default_session"] = {
                "path": str(p),
                "name": project_name or p.name,
                "verified_at": time.time(),
            }

    def get_active_project(self, session_id: str = "default_session") -> Optional[Dict[str, Any]]:
        with self._lock:
            entry = self._by_session.get(session_id or "default_session")
            if not entry:
                return None
            p = Path(entry["path"])
            if not p.exists() or not p.is_dir() or is_reparse_point(p) or not _is_git_repo(p):
                # Invalidated — clear stale entry
                self._by_session.pop(session_id or "default_session", None)
                return None
            return dict(entry)

    def clear(self, session_id: Optional[str] = None) -> None:
        with self._lock:
            if session_id is None:
                self._by_session.clear()
            else:
                self._by_session.pop(session_id, None)


_global_project_cache = ProjectContextCache()


def get_project_context_cache() -> ProjectContextCache:
    return _global_project_cache


def _default_search_roots(extra_roots: Optional[Sequence[Path]] = None) -> List[Path]:
    """Dynamically resolve likely development roots under the current user profile."""
    home = Path.home().resolve()
    roots: List[Path] = []
    seen: Set[str] = set()

    def _add(p: Path) -> None:
        try:
            rp = p.resolve()
            key = os.path.normcase(str(rp))
            if key not in seen and rp.exists() and rp.is_dir() and not is_reparse_point(rp):
                seen.add(key)
                roots.append(rp)
        except OSError:
            pass

    if extra_roots:
        for r in extra_roots:
            _add(Path(r))
    for rel in _DEFAULT_DEV_ROOT_NAMES:
        _add(home / rel)
    return roots


def discover_project(
    query: str,
    *,
    workspace_hint: Optional[str | Path] = None,
    recent_projects: Optional[Sequence[str | Path]] = None,
    roots: Optional[Sequence[str | Path]] = None,
    max_depth: int = 3,
    max_entries: int = 2000,
    timeout_sec: float = 5.0,
    session_id: str = "default_session",
    record_if_resolved: bool = True,
) -> ProjectDiscoveryResult:
    """Discover a local Git project matching a natural-language query."""
    clean_query = extract_project_query_from_utterance(query)
    q_tokens = normalize_project_tokens(clean_query)
    q_compact = "".join(q_tokens)

    if not q_tokens:
        return ProjectDiscoveryResult(
            status="NOT_FOUND",
            query=query,
            normalized_tokens=[],
        )

    deadline = time.monotonic() + max(0.2, float(timeout_sec))
    visited = 0
    timed_out = False
    truncated = False

    hint_paths: Set[str] = set()
    recent_paths: Set[str] = set()

    if workspace_hint:
        try:
            hint_paths.add(os.path.normcase(str(Path(workspace_hint).resolve())))
        except OSError:
            pass
    if recent_projects:
        for rp in recent_projects:
            try:
                recent_paths.add(os.path.normcase(str(Path(rp).resolve())))
            except OSError:
                pass

    # Include session cached project as a hint (never bypassing validation)
    cached = _global_project_cache.get_active_project(session_id)
    if cached:
        recent_paths.add(os.path.normcase(cached["path"]))

    # Explicit roots override default home scan (useful for tests and scoped workspaces)
    if roots is not None:
        search_roots: List[Path] = []
        seen_r: Set[str] = set()
        for r in roots:
            try:
                rp = Path(r).resolve()
                rk = os.path.normcase(str(rp))
                if rk not in seen_r and rp.exists() and rp.is_dir() and not is_reparse_point(rp):
                    seen_r.add(rk)
                    search_roots.append(rp)
            except OSError:
                continue
    else:
        search_roots = _default_search_roots()

    # Track discovered git repos uniquely by normalized absolute path
    candidates_by_path: Dict[str, ProjectCandidate] = {}

    def _inspect_dir(d: Path) -> bool:
        """Inspect a candidate dir; return True if it is a valid git repo."""
        try:
            rd = d.resolve()
        except OSError:
            return False
        if not _is_git_repo(rd):
            return False
        key = os.path.normcase(str(rd))
        if key in candidates_by_path:
            return True
        readme_excerpt, _ = _read_readme_excerpt_safe(rd)
        score, reasons = _score_candidate(
            query_tokens=q_tokens,
            query_compact=q_compact,
            repo_dir=rd,
            readme_excerpt=readme_excerpt,
            is_workspace_hint=(key in hint_paths),
            is_recent_verified=(key in recent_paths),
        )
        if score >= 0.45:
            candidates_by_path[key] = ProjectCandidate(
                path=str(rd),
                name=rd.name,
                score=score,
                is_git_repo=True,
                reasons=reasons,
                readme_excerpt=readme_excerpt,
                untrusted_metadata=True,
            )
        return True

    # Phase 1: check workspace hint & recent verified paths immediately
    for p_str in list(hint_paths) + list(recent_paths):
        p = Path(p_str)
        if p.exists() and p.is_dir() and not is_reparse_point(p):
            _inspect_dir(p)

    # Phase 2: bounded BFS across authorized roots (never following symlinks/junctions)
    for root in search_roots:
        if time.monotonic() >= deadline:
            timed_out = True
            break
        if visited >= max_entries:
            truncated = True
            break
        queue: List[Tuple[Path, int]] = [(root, 0)]
        while queue:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            if visited >= max_entries:
                truncated = True
                break
            current, depth = queue.pop(0)
            try:
                if not current.resolve().is_relative_to(root):
                    continue
            except (OSError, ValueError):
                continue

            if depth > 0 and _inspect_dir(current):
                # Do not recurse deeply inside a discovered git repository
                continue

            if depth >= max_depth:
                continue

            try:
                with os.scandir(current) as it:
                    for entry in it:
                        visited += 1
                        if visited > max_entries:
                            truncated = True
                            break
                        if time.monotonic() >= deadline:
                            timed_out = True
                            break
                        if entry.name.lower() in _SKIP_DIRS:
                            continue
                        try:
                            if is_reparse_point(entry.path):
                                continue
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            queue.append((Path(entry.path), depth + 1))
                        except OSError:
                            continue
            except (PermissionError, OSError):
                continue

    ranked = sorted(
        candidates_by_path.values(),
        key=lambda c: (-c.score, c.name.lower(), c.path.lower()),
    )

    if not ranked:
        return ProjectDiscoveryResult(
            status="NOT_FOUND",
            query=query,
            normalized_tokens=q_tokens,
            visited_entries=visited,
            searched_roots=[str(r) for r in search_roots],
            timed_out=timed_out,
            truncated=truncated,
        )

    top = ranked[0]
    # Ambiguity rule 1: multiple plausible candidates with close scores
    close_competitors = [
        c for c in ranked[1:]
        if (top.score - c.score) <= 0.12 and c.score >= 0.50
    ]
    if close_competitors:
        options = [top] + close_competitors[:4]
        labels = ", ".join(f"{c.name} ({c.path})" for c in options)
        return ProjectDiscoveryResult(
            status="AMBIGUOUS",
            query=query,
            normalized_tokens=q_tokens,
            candidates=options,
            clarification_question=f"I found multiple matching repositories: {labels}. Which project should I inspect?",
            visited_entries=visited,
            searched_roots=[str(r) for r in search_roots],
            timed_out=timed_out,
            truncated=truncated,
        )

    # Ambiguity rule 2: single weak partial overlap (< 0.60) on multi-token query — do not guess!
    if top.score < 0.60:
        return ProjectDiscoveryResult(
            status="AMBIGUOUS",
            query=query,
            normalized_tokens=q_tokens,
            candidates=ranked[:4],
            clarification_question=(
                f"I only found a partial match: {top.name} ({top.path}). "
                f"Is that the project you meant?"
            ),
            visited_entries=visited,
            searched_roots=[str(r) for r in search_roots],
            timed_out=timed_out,
            truncated=truncated,
        )

    if record_if_resolved:
        _global_project_cache.record_verified(session_id, top.path, top.name)
    logger.info(
        f"[ProjectDiscovery] Resolved '{query}' -> '{top.path}' "
        f"(score={top.score:.2f}, reasons={top.reasons}, visited={visited})"
    )
    return ProjectDiscoveryResult(
        status="RESOLVED",
        query=query,
        normalized_tokens=q_tokens,
        selected=top,
        candidates=ranked[:5],
        visited_entries=visited,
        searched_roots=[str(r) for r in search_roots],
        timed_out=timed_out,
        truncated=truncated,
    )


__all__ = [
    "ProjectCandidate",
    "ProjectDiscoveryResult",
    "ProjectContextCache",
    "discover_project",
    "extract_project_query_from_utterance",
    "get_project_context_cache",
    "normalize_project_tokens",
]
