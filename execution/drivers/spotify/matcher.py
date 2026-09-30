"""
Spotify Search Result Classification, Scoring, and Selection.

Provides structured modeling for Spotify candidates (tracks, albums, artists, playlists, podcasts)
and deterministic intent-aware selection without blind first-result clicks.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import Enum
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger

SPOTIFY_NOISE_WORDS = {
    "play", "by", "on", "the", "a", "an", "and", "in", "of", "for", "to",
    "spotify", "song", "songs", "music", "track", "tracks"
}

# Explicit deterministic failure codes
SPOTIFY_NO_RESULTS = "SPOTIFY_NO_RESULTS"
SPOTIFY_AMBIGUOUS_RESULT = "SPOTIFY_AMBIGUOUS_RESULT"
SPOTIFY_TRACK_NOT_FOUND = "SPOTIFY_TRACK_NOT_FOUND"
SPOTIFY_PLAYLIST_NOT_FOUND = "SPOTIFY_PLAYLIST_NOT_FOUND"
SPOTIFY_ALBUM_NOT_FOUND = "SPOTIFY_ALBUM_NOT_FOUND"
SPOTIFY_ARTIST_NOT_FOUND = "SPOTIFY_ARTIST_NOT_FOUND"
SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING = "SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING"
SPOTIFY_ALBUM_OPENED_BUT_NOT_PLAYING = "SPOTIFY_ALBUM_OPENED_BUT_NOT_PLAYING"
SPOTIFY_TRACK_PLAYBACK_FAILED = "SPOTIFY_TRACK_PLAYBACK_FAILED"
SPOTIFY_PLAYBACK_STATE_UNKNOWN = "SPOTIFY_PLAYBACK_STATE_UNKNOWN"
SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED = "SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED"


class SpotifyResultType(str, Enum):
    TRACK = "TRACK"
    PLAYLIST = "PLAYLIST"
    ALBUM = "ALBUM"
    ARTIST = "ARTIST"
    PODCAST = "PODCAST"
    UNKNOWN = "UNKNOWN"


@dataclass
class SpotifySearchResult:
    """
    Structured Spotify candidate result.
    """
    result_type: SpotifyResultType
    title: str
    artist: str = ""
    album: str = ""
    owner: str = ""
    uri: str = ""
    id: str = ""
    index: int = 0
    match_score: float = 0.0
    matched: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        t_val = self.result_type.value if hasattr(self.result_type, "value") else str(self.result_type)
        return {
            "type": t_val.lower(),
            "result_type": t_val.upper(),
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "owner": self.owner,
            "uri": self.uri,
            "id": self.id or self.uri,
            "index": self.index,
            "match_score": round(self.match_score, 3),
            "matched": self.matched,
            "metadata": self.metadata,
        }


def normalize_query(query: str) -> str:
    """Cleans up search query while preserving core track/artist intent."""
    if not query:
        return ""
    q = query.strip()
    q = re.sub(r'^(?:play\s+)?(?:the\s+)?(?:song\s+)?', '', q, flags=re.IGNORECASE).strip()
    q = re.sub(r'\s+(?:on|in)\s+spotify$', '', q, flags=re.IGNORECASE).strip()
    return q


def parse_query_intent(query: str) -> Dict[str, Any]:
    """
    Deterministically extracts structured intent from user query:
    e.g.:
      "play dude songs" -> TRACK intent (is_collection=True)
      "play Telugu love songs" -> TRACK intent (is_collection=True)
      "play Believer by Imagine Dragons" -> TRACK intent (title='Believer', artist='Imagine Dragons')
      "play my workout playlist" -> PLAYLIST intent
      "play Telugu hits playlist" -> PLAYLIST intent
      "play the album Divide" -> ALBUM intent
      "play songs by Anirudh" -> TRACK intent (artist='Anirudh')
    """
    clean_q = normalize_query(query)
    lower = clean_q.lower()

    # 1. Explicit Playlist Intent
    if re.search(r'\b(?:playlists?|my\s+playlist)\b', lower):
        target_name = re.sub(r'\b(?:the\s+)?(?:playlist|playlists|my\s+playlist)\b', '', clean_q, flags=re.I).strip()
        return {
            "query": clean_q,
            "title": target_name or clean_q,
            "requested_type": SpotifyResultType.PLAYLIST,
            "preferred_type": SpotifyResultType.PLAYLIST,
            "is_collection": True,
        }

    # 2. Explicit Album Intent
    if re.search(r'\b(?:the\s+)?albums?\b', lower):
        target_name = re.sub(r'\b(?:the\s+)?albums?\b', '', clean_q, flags=re.I).strip()
        return {
            "query": clean_q,
            "title": target_name or clean_q,
            "requested_type": SpotifyResultType.ALBUM,
            "preferred_type": SpotifyResultType.ALBUM,
            "is_collection": True,
        }

    # 3. Explicit Artist Intent (e.g. "play artist Anirudh")
    if re.match(r'^(?:the\s+)?artists?\s+(.+)$', lower):
        m_art = re.match(r'^(?:the\s+)?artists?\s+(.+)$', clean_q, re.I)
        target_name = m_art.group(1).strip() if m_art else clean_q
        return {
            "query": clean_q,
            "title": target_name,
            "artist": target_name,
            "requested_type": SpotifyResultType.ARTIST,
            "preferred_type": SpotifyResultType.ARTIST,
            "is_collection": True,
        }

    # 4. "songs by <artist>" or "<title> by <artist>" -> TRACK intent
    m_by = re.search(r'(?:songs?\s+by|by)\s+(.+)$', clean_q, re.IGNORECASE)
    if m_by:
        artist_name = m_by.group(1).strip()
        title_part = clean_q[:m_by.start()].strip()
        title_part = re.sub(r'^(?:play\s+)?(?:the\s+)?(?:songs?\s+)?', '', title_part, flags=re.I).strip()
        is_artist_collection = not bool(title_part)
        return {
            "query": clean_q,
            "title": title_part or clean_q,
            "artist": artist_name,
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.ARTIST if is_artist_collection else SpotifyResultType.TRACK,
            "is_collection": is_artist_collection,
        }

    # 5. "<name> songs" / "songs from <movie>" -> TRACK intent
    m_from = re.search(r'songs?\s+from\s+(.+)$', clean_q, re.IGNORECASE)
    if m_from:
        movie_or_album = m_from.group(1).strip()
        return {
            "query": clean_q,
            "title": movie_or_album,
            "album": movie_or_album,
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.ALBUM,
            "is_collection": True,
        }

    m_songs = re.search(r'^(.+?)\s+songs?$', clean_q, re.IGNORECASE)
    if m_songs:
        entity = m_songs.group(1).strip()
        return {
            "query": clean_q,
            "title": entity,
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.TRACK,
            "is_collection": True,
        }

    # 6. "the song <title>" or "song <title>" -> TRACK intent
    m_song = re.match(r'^(?:the\s+)?song\s+(.+)$', clean_q, re.IGNORECASE)
    if m_song:
        return {
            "query": clean_q,
            "title": m_song.group(1).strip(),
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.TRACK,
            "is_collection": False,
        }

    # 7. Default: Song / Track request
    return {
        "query": clean_q,
        "title": clean_q,
        "requested_type": SpotifyResultType.TRACK,
        "preferred_type": SpotifyResultType.TRACK,
        "is_collection": False,
    }


def compute_match_score(
    candidate_title: str,
    query: str,
    candidate_artist: str = "",
    query_artist: str = "",
    candidate_type: SpotifyResultType = SpotifyResultType.TRACK,
    preferred_type: SpotifyResultType = SpotifyResultType.TRACK,
) -> float:
    """Computes a composite similarity score between query intent and search candidate."""
    if not candidate_title or not query:
        return 0.0

    c_clean = candidate_title.lower().strip()
    q_clean = query.lower().strip()

    # Exact string match or soundtrack title prefix (e.g. "Dude (From 'Aavesham')")
    if c_clean == q_clean:
        score = 1.0
    elif re.match(rf"^{re.escape(q_clean)}\s*[\(\-–]", c_clean):
        score = 0.98
    else:
        # Token salience match
        q_tokens = set(re.findall(r'\b[a-z0-9]+\b', q_clean)) - SPOTIFY_NOISE_WORDS
        c_tokens = set(re.findall(r'\b[a-z0-9]+\b', c_clean)) - SPOTIFY_NOISE_WORDS

        if q_tokens and c_tokens:
            overlap = len(q_tokens & c_tokens) / len(q_tokens)
        else:
            overlap = 0.0

        seq_score = SequenceMatcher(None, c_clean, q_clean).ratio()
        score = max(overlap * 0.9, seq_score)

    # Bonus for matching requested artist
    if query_artist and candidate_artist:
        a_seq = SequenceMatcher(None, query_artist.lower(), candidate_artist.lower()).ratio()
        score = (score * 0.6) + (a_seq * 0.4)

    # Bonus if candidate title starts with the primary query token
    salient_q = [t for t in re.findall(r'\b[a-z0-9]+\b', q_clean) if t not in SPOTIFY_NOISE_WORDS]
    primary_token = salient_q[0] if salient_q else (q_clean.split()[0] if q_clean else "")
    if primary_token and c_clean.startswith(primary_token):
        score = min(1.0, score + 0.05)

    # Secondary tie-breaking bonus for matching all raw query tokens (e.g. "songs")
    raw_q_tokens = set(re.findall(r'\b[a-z0-9]+\b', q_clean))
    raw_c_tokens = set(re.findall(r'\b[a-z0-9]+\b', c_clean))
    if raw_q_tokens and raw_c_tokens:
        raw_overlap = len(raw_q_tokens & raw_c_tokens) / len(raw_q_tokens)
        score = min(1.0, score + (raw_overlap * 0.03))

    # Bonus if type matches preferred type
    if candidate_type == preferred_type:
        score = min(1.0, score + 0.05)

    return score


def select_search_result(
    candidates: List[SpotifySearchResult] | List[Dict[str, Any]],
    intent: Dict[str, Any],
) -> Tuple[Optional[SpotifySearchResult], str]:
    """
    Authoritative deterministic result-selection function:
    Filters and scores candidates by requested intent type BEFORE choosing the result.
    Never allows a playlist to win a track-selection request simply because it appeared earlier.
    Returns: (selected_result, status_code)
    """
    if not candidates:
        return None, SPOTIFY_NO_RESULTS

    # Normalize to SpotifySearchResult instances
    norm_candidates: List[SpotifySearchResult] = []
    for idx, c in enumerate(candidates):
        if isinstance(c, SpotifySearchResult):
            norm_candidates.append(c)
        elif isinstance(c, dict):
            r_type_raw = str(c.get("type") or c.get("result_type") or "TRACK").upper()
            try:
                r_type = SpotifyResultType(r_type_raw)
            except ValueError:
                r_type = SpotifyResultType.TRACK
            norm_candidates.append(SpotifySearchResult(
                result_type=r_type,
                title=c.get("title") or c.get("name") or "",
                artist=c.get("artist") or c.get("subtitle") or "",
                album=c.get("album") or "",
                owner=c.get("owner") or "",
                uri=c.get("uri") or "",
                id=str(c.get("id") or ""),
                index=idx,
                match_score=float(c.get("match_score", 0.0)),
                matched=bool(c.get("matched", True)),
                metadata=dict(c),
            ))

    req_type_raw = intent.get("requested_type") or intent.get("preferred_type") or SpotifyResultType.TRACK
    if isinstance(req_type_raw, str):
        try:
            requested_type = SpotifyResultType(req_type_raw.upper())
        except ValueError:
            requested_type = SpotifyResultType.TRACK
    else:
        requested_type = req_type_raw

    target_q = intent.get("title") or intent.get("query") or ""
    query_artist = intent.get("artist", "")
    is_collection = bool(intent.get("is_collection", False))

    # Recalculate match scores for all candidates
    for c in norm_candidates:
        c.match_score = compute_match_score(
            candidate_title=c.title,
            query=target_q,
            candidate_artist=c.artist,
            query_artist=query_artist,
            candidate_type=c.result_type,
            preferred_type=requested_type,
        )
        c.matched = (c.match_score >= 0.35)

    # 1. TRACK intent
    if requested_type == SpotifyResultType.TRACK:
        track_candidates = [c for c in norm_candidates if c.result_type == SpotifyResultType.TRACK]

        # If query specified an artist collection (e.g. "songs by Queen") and no track matches the artist,
        # allow artist or playlist candidates matching that artist
        if query_artist and is_collection:
            matching_artist_tracks = [c for c in track_candidates if query_artist.lower() in c.artist.lower()]
            if not matching_artist_tracks:
                art_cand = [
                    c for c in norm_candidates
                    if c.result_type in (SpotifyResultType.ARTIST, SpotifyResultType.PLAYLIST)
                    and query_artist.lower() in (c.title.lower() + " " + c.artist.lower())
                ]
                if art_cand:
                    art_cand.sort(key=lambda c: c.match_score, reverse=True)
                    return art_cand[0], "OK"

        if not track_candidates:
            # Check if any candidate exists at all
            return None, SPOTIFY_TRACK_NOT_FOUND

        track_candidates.sort(key=lambda c: c.match_score, reverse=True)
        best_track = track_candidates[0]

        # Check ambiguity only for specific title queries, not general collections
        if not is_collection and len(track_candidates) >= 2:
            r0 = track_candidates[0]
            r1 = track_candidates[1]
            if (
                abs(r0.match_score - r1.match_score) <= 0.015
                and r0.title.lower().strip() != r1.title.lower().strip()
                and r0.match_score >= 0.70
                and r0.match_score < 0.99
            ):
                logger.info(f"[select_search_result] Ambiguous tracks: '{r0.title}' vs '{r1.title}'")
                return None, SPOTIFY_AMBIGUOUS_RESULT

        return best_track, "OK"

    # 2. PLAYLIST intent
    elif requested_type == SpotifyResultType.PLAYLIST:
        playlist_candidates = [c for c in norm_candidates if c.result_type == SpotifyResultType.PLAYLIST]
        if not playlist_candidates:
            return None, SPOTIFY_PLAYLIST_NOT_FOUND

        playlist_candidates.sort(key=lambda c: c.match_score, reverse=True)
        return playlist_candidates[0], "OK"

    # 3. ALBUM intent
    elif requested_type == SpotifyResultType.ALBUM:
        album_candidates = [c for c in norm_candidates if c.result_type == SpotifyResultType.ALBUM]
        if not album_candidates:
            return None, SPOTIFY_ALBUM_NOT_FOUND

        album_candidates.sort(key=lambda c: c.match_score, reverse=True)
        return album_candidates[0], "OK"

    # 4. ARTIST intent
    elif requested_type == SpotifyResultType.ARTIST:
        return None, SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED

    # Fallback to strongest matching candidate
    norm_candidates.sort(key=lambda c: c.match_score, reverse=True)
    return norm_candidates[0], "OK"


def analyze_and_rank_results(
    raw_results: List[Dict[str, Any]],
    user_query: str,
) -> Tuple[Optional[SpotifySearchResult], List[SpotifySearchResult]]:
    """
    Ranks candidates, classifies their result types, and selects the best matching candidate.
    Returns: (selected_result, ranked_results)
    """
    intent = parse_query_intent(user_query)
    target_q = intent.get("title") or intent.get("query") or user_query
    preferred_type = intent.get("requested_type", SpotifyResultType.TRACK)
    query_artist = intent.get("artist", "")

    candidates: List[SpotifySearchResult] = []

    for idx, item in enumerate(raw_results):
        title = item.get("title") or item.get("name") or ""
        artist = item.get("artist") or item.get("subtitle") or ""
        album = item.get("album") or ""
        owner = item.get("owner") or ""
        uri = item.get("uri") or f"spotify:search:{urllib.parse.quote(title or user_query)}"
        r_type_str = str(item.get("type") or item.get("result_type") or "TRACK").upper()

        try:
            r_type = SpotifyResultType(r_type_str)
        except ValueError:
            r_type = SpotifyResultType.TRACK

        score = compute_match_score(
            candidate_title=title,
            query=target_q,
            candidate_artist=artist,
            query_artist=query_artist,
            candidate_type=r_type,
            preferred_type=preferred_type,
        )

        candidates.append(SpotifySearchResult(
            result_type=r_type,
            title=title,
            artist=artist,
            album=album,
            owner=owner,
            uri=uri,
            id=str(item.get("id") or uri),
            index=idx,
            match_score=score,
            matched=score >= 0.35,
            metadata=dict(item),
        ))

    # Rank with preference for requested type
    candidates.sort(
        key=lambda c: (
            1 if c.result_type == preferred_type else 0,
            c.match_score,
            1 if c.result_type == SpotifyResultType.TRACK else 0
        ),
        reverse=True
    )

    if not candidates:
        if raw_results is not None and len(raw_results) == 0:
            return None, []

        norm_q = normalize_query(user_query)
        encoded = urllib.parse.quote(norm_q)
        synth = SpotifySearchResult(
            result_type=preferred_type,
            title=norm_q.title(),
            uri=f"spotify:search:{encoded}",
            match_score=0.90,
            matched=True,
        )
        return synth, [synth]

    best, _ = select_search_result(candidates, intent)
    return best, candidates


__all__ = [
    "SpotifyResultType",
    "SpotifySearchResult",
    "SPOTIFY_NOISE_WORDS",
    "SPOTIFY_NO_RESULTS",
    "SPOTIFY_AMBIGUOUS_RESULT",
    "SPOTIFY_TRACK_NOT_FOUND",
    "SPOTIFY_PLAYLIST_NOT_FOUND",
    "SPOTIFY_ALBUM_NOT_FOUND",
    "SPOTIFY_ARTIST_NOT_FOUND",
    "SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING",
    "SPOTIFY_ALBUM_OPENED_BUT_NOT_PLAYING",
    "SPOTIFY_TRACK_PLAYBACK_FAILED",
    "SPOTIFY_PLAYBACK_STATE_UNKNOWN",
    "SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED",
    "normalize_query",
    "parse_query_intent",
    "compute_match_score",
    "select_search_result",
    "analyze_and_rank_results",
]
