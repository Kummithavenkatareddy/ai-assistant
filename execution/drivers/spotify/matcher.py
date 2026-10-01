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


class SpotifyQueryType(str, Enum):
    SPECIFIC_TRACK_QUERY = "SPECIFIC_TRACK_QUERY"
    GENERIC_MUSIC_REQUEST = "GENERIC_MUSIC_REQUEST"
    PLAYLIST_QUERY = "PLAYLIST_QUERY"
    ARTIST_QUERY = "ARTIST_QUERY"
    ALBUM_QUERY = "ALBUM_QUERY"


def classify_spotify_query(query: str) -> SpotifyQueryType:
    """
    Deterministically classifies Spotify search queries into:
      - GENERIC_MUSIC_REQUEST
      - PLAYLIST_QUERY
      - ARTIST_QUERY
      - ALBUM_QUERY
      - SPECIFIC_TRACK_QUERY
    """
    clean_q = normalize_query(query).strip().lower()
    if clean_q in (
        "songs", "some songs", "music", "some music", "something",
        "play songs", "play some songs", "play music", "play something",
        "a song", "any song", "tracks", "some tracks"
    ):
        return SpotifyQueryType.GENERIC_MUSIC_REQUEST

    if re.search(r'\b(?:playlists?|my\s+playlist|mix|mixes|my\s+mix)\b', clean_q):
        return SpotifyQueryType.PLAYLIST_QUERY

    if re.search(r'\b(?:the\s+)?albums?\b', clean_q):
        return SpotifyQueryType.ALBUM_QUERY

    if re.match(r'^(?:the\s+)?artists?\s+(.+)$', clean_q):
        return SpotifyQueryType.ARTIST_QUERY

    return SpotifyQueryType.SPECIFIC_TRACK_QUERY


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
    q_type = classify_spotify_query(query)

    # 0. Generic Music Request (e.g. "play songs", "play music", "play something")
    if q_type == SpotifyQueryType.GENERIC_MUSIC_REQUEST:
        return {
            "query": clean_q,
            "title": clean_q,
            "query_type": SpotifyQueryType.GENERIC_MUSIC_REQUEST,
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.TRACK,
            "is_collection": False,
            "is_generic": True,
        }

    # 1. Explicit Playlist / Mix Intent
    if re.search(r'\b(?:playlists?|my\s+playlist|mix|mixes|my\s+mix)\b', lower):
        target_name = re.sub(r'\b(?:the\s+)?(?:playlist|playlists|my\s+playlist|mix|mixes|my\s+mix)\b', '', clean_q, flags=re.I).strip()
        return {
            "query": clean_q,
            "title": target_name or clean_q,
            "query_type": SpotifyQueryType.PLAYLIST_QUERY,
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
            "query_type": SpotifyQueryType.ALBUM_QUERY,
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
            "query_type": SpotifyQueryType.ARTIST_QUERY,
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
            "query_type": SpotifyQueryType.ARTIST_QUERY if is_artist_collection else SpotifyQueryType.SPECIFIC_TRACK_QUERY,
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
            "query_type": SpotifyQueryType.SPECIFIC_TRACK_QUERY,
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
            "query_type": SpotifyQueryType.SPECIFIC_TRACK_QUERY,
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
            "query_type": SpotifyQueryType.SPECIFIC_TRACK_QUERY,
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.TRACK,
            "is_collection": False,
        }

    # 7. Default: Specific Song / Track request
    return {
        "query": clean_q,
        "title": clean_q,
        "query_type": SpotifyQueryType.SPECIFIC_TRACK_QUERY,
        "requested_type": SpotifyResultType.TRACK,
        "preferred_type": SpotifyResultType.TRACK,
        "is_collection": False,
    }


def clean_metadata_title(title: str) -> str:
    """
    Cleans metadata suffixes, feature tags, audio/video tags, remaster tags,
    and soundtrack annotations while preserving the core song title.
    Examples:
      "Love (feat. Gwen Stefani)" -> "Love"
      "Love [Official Audio]" -> "Love"
      "Love - Remastered" -> "Love"
      "Dude (From 'Aavesham')" -> "Dude"
      "Bagundhi Po - Sid Sriram" -> "Bagundhi Po"
    """
    if not title:
        return ""
    t = title.strip()

    patterns = [
        r'\s*[\(\[]\s*(?:feat|featuring|ft|with)\b[^\)\]]*[\)\]]',
        r'\s*[\(\[]\s*official\s+(?:audio|video|music\s+video|lyric\s+video|visualizer)[^\)\]]*[\)\]]',
        r'\s*[\(\[]\s*(?:audio|video|music\s+video|lyrics?|visualizer)\s*[\)\]]',
        r'\s*[\(\[]\s*(?:remastered|remaster|\d{4}\s+remaster)[^\)\]]*[\)\]]',
        r'\s*[\(\[]\s*(?:deluxe|expanded|bonus\s+track|anniversary)[^\)\]]*[\)\]]',
        r'\s*[\(\[]\s*(?:from\s+[\'\"].+?[\'\"]|from\s+.+?|original\s+soundtrack|ost)[^\)\]]*[\)\]]',
        r'\s*[\(\[]\s*(?:live|acoustic|radio\s+edit|single\s+version)[^\)\]]*[\)\]]',
        r'\s*[-–—]\s*(?:remastered|remaster|\d{4}\s+remaster|live|official\s+audio).*$',
    ]
    for pat in patterns:
        t = re.sub(pat, '', t, flags=re.IGNORECASE)

    t = re.sub(r'[\s\-–—:]+$', '', t).strip()
    return t or title.strip()


def is_container_title(title: str) -> bool:
    """Checks if a title indicates a playlist, mix, radio, or collection container."""
    if not title:
        return False
    t = title.lower()
    return bool(re.search(
        r'\b(?:mix|mixes|daily\s+mix|playlist|playlists|radio|station|compilation|collection|greatest\s+hits|best\s+of|top\s+songs|all\s+songs|viral\s+trending|this\s+is)\b',
        t
    ))


def parse_spotify_window_title(
    window_title: str,
    expected_artist: str = "",
    expected_title: str = "",
) -> Tuple[str, str]:
    """
    Parses Spotify window title into (title, artist).
    Spotify desktop window title is typically 'Artist - Title' or 'Title - Artist' or 'Title'.
    """
    if not window_title or window_title in ("Spotify", "Spotify Free", "Spotify Premium", "None"):
        return "", ""

    parts = re.split(r'\s+[-–—]\s+', window_title, maxsplit=1)
    if len(parts) == 2:
        p1, p2 = parts[0].strip(), parts[1].strip()
        # Heuristic 1: If expected_artist is provided, check if p1 or p2 matches expected_artist
        if expected_artist:
            p1_art_ratio = SequenceMatcher(None, expected_artist.lower(), p1.lower()).ratio()
            p2_art_ratio = SequenceMatcher(None, expected_artist.lower(), p2.lower()).ratio()
            if p1_art_ratio > p2_art_ratio and p1_art_ratio >= 0.6:
                return clean_metadata_title(p2), p1
            elif p2_art_ratio > p1_art_ratio and p2_art_ratio >= 0.6:
                return clean_metadata_title(p1), p2

        # Heuristic 2: If expected_title is provided, check if p1 or p2 matches expected_title
        if expected_title:
            exp_clean = clean_metadata_title(expected_title).lower()
            exp_tokens = set(re.findall(r'\b[a-z0-9]+\b', exp_clean)) - SPOTIFY_NOISE_WORDS
            p1_clean = clean_metadata_title(p1).lower()
            p2_clean = clean_metadata_title(p2).lower()
            p1_tokens = set(re.findall(r'\b[a-z0-9]+\b', p1_clean)) - SPOTIFY_NOISE_WORDS
            p2_tokens = set(re.findall(r'\b[a-z0-9]+\b', p2_clean)) - SPOTIFY_NOISE_WORDS

            p1_tok_overlap = (len(exp_tokens & p1_tokens) / len(exp_tokens)) if exp_tokens else 0.0
            p2_tok_overlap = (len(exp_tokens & p2_tokens) / len(exp_tokens)) if exp_tokens else 0.0

            p1_t_ratio = max(SequenceMatcher(None, exp_clean, p1_clean).ratio(), p1_tok_overlap)
            p2_t_ratio = max(SequenceMatcher(None, exp_clean, p2_clean).ratio(), p2_tok_overlap)
            if p1_t_ratio > p2_t_ratio and p1_t_ratio >= 0.5:
                return clean_metadata_title(p1), p2
            elif p2_t_ratio > p1_t_ratio and p2_t_ratio >= 0.5:
                return clean_metadata_title(p2), p1

        # Standard Spotify format is "Artist - Title"
        return clean_metadata_title(p2), p1

    return clean_metadata_title(window_title), ""


def compute_match_score(
    candidate_title: str,
    query: str,
    candidate_artist: str = "",
    query_artist: str = "",
    candidate_type: SpotifyResultType = SpotifyResultType.TRACK,
    preferred_type: SpotifyResultType = SpotifyResultType.TRACK,
    query_type: Optional[SpotifyQueryType] = None,
) -> float:
    """Computes a composite similarity score between query intent and search candidate."""
    if not candidate_title or not query:
        return 0.0

    c_raw = candidate_title.lower().strip()
    q_raw = query.lower().strip()
    c_clean = clean_metadata_title(candidate_title).lower().strip()
    q_clean = clean_metadata_title(query).lower().strip()

    # SECTION 19: Penalize generic music terms matching literal track titles
    if (
        query_type == SpotifyQueryType.GENERIC_MUSIC_REQUEST
        or (q_clean in ("songs", "song", "music", "tracks", "track", "some songs", "something") and c_clean in ("songs", "song", "music", "tracks", "track"))
    ):
        return 0.1

    # Exact string match on raw or cleaned titles
    if c_raw == q_raw or c_clean == q_clean:
        base_score = 1.0
    elif re.match(rf"^{re.escape(q_clean)}\s*[\(\-–—]", c_raw):
        base_score = 0.98
    elif c_clean.startswith(q_clean) or q_clean.startswith(c_clean):
        base_score = 0.95
    else:
        # Token salience match
        q_tokens = set(re.findall(r'\b[a-z0-9]+\b', q_clean)) - SPOTIFY_NOISE_WORDS
        c_tokens = set(re.findall(r'\b[a-z0-9]+\b', c_clean)) - SPOTIFY_NOISE_WORDS

        if q_tokens and c_tokens:
            overlap = len(q_tokens & c_tokens) / len(q_tokens)
        else:
            overlap = 0.0

        seq_score = SequenceMatcher(None, c_clean, q_clean).ratio()
        base_score = max(overlap * 0.9, seq_score)

    score = base_score

    # Artist constraint and bonus
    if query_artist:
        cand_art = candidate_artist or ""
        if not cand_art and any(sep in candidate_title for sep in (" - ", " — ", " – ")):
            _, extracted_art = parse_spotify_window_title(candidate_title, expected_artist=query_artist)
            cand_art = extracted_art

        if cand_art:
            art_clean_q = query_artist.lower().strip()
            art_clean_c = cand_art.lower().strip()
            art_ratio = SequenceMatcher(None, art_clean_q, art_clean_c).ratio()
            if art_clean_q in art_clean_c or art_clean_c in art_clean_q or art_ratio >= 0.75:
                # Strong artist match bonus
                score = (base_score * 0.55) + (art_ratio * 0.45)
                score = min(1.0, score + 0.10)
            else:
                # Conflicting artist penalty: do not allow wrong artist to beat requested artist
                score = base_score * 0.35
        else:
            # Candidate artist not confirmed
            score = base_score * 0.85

    # Strongly penalize containers when user asked for an individual track
    if preferred_type == SpotifyResultType.TRACK:
        if candidate_type in (SpotifyResultType.PLAYLIST, SpotifyResultType.ALBUM, SpotifyResultType.PODCAST) or is_container_title(candidate_title):
            score = min(score, 0.40)
    elif candidate_type == preferred_type:
        score = min(1.0, score + 0.05)

    # Bonus if candidate title starts with the primary query token
    salient_q = [t for t in re.findall(r'\b[a-z0-9]+\b', q_clean) if t not in SPOTIFY_NOISE_WORDS]
    primary_token = salient_q[0] if salient_q else (q_clean.split()[0] if q_clean else "")
    if primary_token and c_clean.startswith(primary_token):
        score = min(1.0, score + 0.05)

    return score


def select_search_result(
    candidates: List[SpotifySearchResult] | List[Dict[str, Any]],
    intent: Dict[str, Any],
) -> Tuple[Optional[SpotifySearchResult], str]:
    """
    Authoritative deterministic result-selection function:
    Filters and scores candidates by requested intent type BEFORE choosing the result.
    Never allows a playlist/mix to win a track-selection request simply because it appeared earlier.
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
            query_type=intent.get("query_type"),
        )
        c.matched = (c.match_score >= 0.35)

    # 1. TRACK intent
    if requested_type == SpotifyResultType.TRACK:
        # Separate pure tracks from containers/mixes
        pure_tracks = [
            c for c in norm_candidates
            if c.result_type == SpotifyResultType.TRACK and not is_container_title(c.title)
        ]
        track_candidates = pure_tracks if pure_tracks else [
            c for c in norm_candidates if c.result_type == SpotifyResultType.TRACK
        ]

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
            return None, SPOTIFY_TRACK_NOT_FOUND

        def track_sort_key(c: SpotifySearchResult):
            art_match = 0
            if query_artist and c.artist:
                if query_artist.lower() in c.artist.lower() or c.artist.lower() in query_artist.lower():
                    art_match = 1
            return (art_match, c.match_score)

        track_candidates.sort(key=track_sort_key, reverse=True)
        best_track = track_candidates[0]

        # Check ambiguity only for specific title queries with similar high scores
        if not is_collection and len(track_candidates) >= 2:
            r0 = track_candidates[0]
            r1 = track_candidates[1]
            if (
                abs(r0.match_score - r1.match_score) <= 0.015
                and r0.title.lower().strip() != r1.title.lower().strip()
                and r0.match_score >= 0.70
                and r0.match_score < 0.99
                and (not query_artist or (r0.artist.lower() == r1.artist.lower()))
            ):
                logger.info(f"[select_search_result] Ambiguous tracks: '{r0.title}' vs '{r1.title}'")
                return None, SPOTIFY_AMBIGUOUS_RESULT

        _log_q = intent.get("query") or target_q
        logger.info(
            f"Spotify selection:\n"
            f'query="{_log_q}"\n'
            f'selected="{best_track.title}" artist="{best_track.artist}" type="track"\n'
            f'score={best_track.match_score:.2f}'
        )
        return best_track, "OK"

    # 2. PLAYLIST intent
    elif requested_type == SpotifyResultType.PLAYLIST:
        playlist_candidates = [
            c for c in norm_candidates
            if c.result_type == SpotifyResultType.PLAYLIST or is_container_title(c.title)
        ]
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


def words_similarity(s1: str, s2: str) -> float:
    """
    Computes word-level alignment similarity between two phrases.
    Requires each salient word in s1 to match a corresponding word in s2.
    Prevents false positives like 'Song A' vs 'Song B' or 'Artist A' vs 'Artist B'.
    """
    w1 = re.findall(r'\b[a-z0-9]+\b', s1.lower())
    w2 = re.findall(r'\b[a-z0-9]+\b', s2.lower())
    if not w1 or not w2:
        return 0.0
    if w1 == w2:
        return 1.0

    if len(w1) == len(w2):
        ratios = [SequenceMatcher(None, a, b).ratio() for a, b in zip(w1, w2)]
        if any(r < 0.5 for r in ratios):
            return 0.0

    total_score = 0.0
    for a in w1:
        best_match = max((SequenceMatcher(None, a, b).ratio() for b in w2), default=0.0)
        total_score += best_match
    return total_score / len(w1)


def match_playback_metadata(
    selected: Dict[str, Any] | SpotifySearchResult,
    currently_playing: str,
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Verifies whether currently playing Spotify item matches the selected candidate.
    Uses tolerant fuzzy matching and metadata awareness, NOT exact equality.
    Returns: (is_match, status_reason, details_dict)
    """
    if not currently_playing or currently_playing in ("Spotify", "Spotify Free", "Spotify Premium", "None"):
        details = {
            "expected_title": "",
            "expected_artist": "",
            "actual_title": "None",
            "actual_artist": "",
            "title_similarity": 0.0,
            "artist_match": False,
            "result": "FAIL",
            "reason": "no active playback detected",
        }
        return False, "NO_ACTIVE_PLAYBACK", details

    sel_dict = selected.to_dict() if hasattr(selected, "to_dict") else dict(selected)
    sel_title = (sel_dict.get("title") or "").strip()
    sel_artist = (sel_dict.get("artist") or "").strip()
    sel_type = str(sel_dict.get("result_type") or sel_dict.get("type") or "TRACK").upper()

    # PLAYLIST / ALBUM: Active playback of any track from the collection is valid
    if sel_type in ("PLAYLIST", "ALBUM"):
        details = {
            "expected_title": sel_title,
            "expected_artist": sel_artist,
            "actual_title": currently_playing,
            "actual_artist": "",
            "title_similarity": 1.0,
            "artist_match": True,
            "result": "PASS",
            "reason": f"active playback verified for container type {sel_type}",
        }
        return True, "VERIFIED", details

    # Parse currently playing window title into title and artist
    playing_title, playing_artist = parse_spotify_window_title(
        currently_playing,
        expected_artist=sel_artist,
        expected_title=sel_title,
    )

    clean_exp_title = clean_metadata_title(sel_title).lower().strip()
    clean_play_title = clean_metadata_title(playing_title).lower().strip()

    # Check for container mismatch: if user selected a track, but Spotify is playing a mix
    if is_container_title(currently_playing) and not is_container_title(sel_title):
        details = {
            "expected_title": sel_title,
            "expected_artist": sel_artist,
            "actual_title": playing_title,
            "actual_artist": playing_artist,
            "title_similarity": 0.0,
            "artist_match": False,
            "result": "FAIL",
            "reason": f"container mismatch: playing container '{currently_playing}' instead of track '{sel_title}'",
        }
        return False, "CONTAINER_MISMATCH", details

    # 1. Title Similarity
    exp_toks = set(re.findall(r'\b[a-z0-9]+\b', clean_exp_title)) - SPOTIFY_NOISE_WORDS
    play_toks = set(re.findall(r'\b[a-z0-9]+\b', clean_play_title)) - SPOTIFY_NOISE_WORDS
    curr_toks = set(re.findall(r'\b[a-z0-9]+\b', currently_playing.lower())) - SPOTIFY_NOISE_WORDS

    w_title_sim = words_similarity(clean_exp_title, clean_play_title)

    if clean_exp_title == clean_play_title or (exp_toks and play_toks and exp_toks == play_toks):
        title_sim = 1.0
    elif clean_exp_title and (clean_play_title.startswith(clean_exp_title) or clean_exp_title.startswith(clean_play_title)):
        title_sim = 0.95
    elif w_title_sim == 0.0:
        # Conflicting words in title
        title_sim = 0.0
    else:
        seq_ratio = SequenceMatcher(None, clean_exp_title, clean_play_title).ratio()
        raw_seq_ratio = SequenceMatcher(None, sel_title.lower().strip(), currently_playing.lower().strip()).ratio()

        tok_overlap = (len(exp_toks & play_toks) / len(exp_toks)) if exp_toks else 0.0
        curr_overlap = (len(exp_toks & curr_toks) / len(exp_toks)) if exp_toks else 0.0

        title_sim = max(seq_ratio, raw_seq_ratio, tok_overlap * 0.9, curr_overlap * 0.9, w_title_sim)

    # 2. Artist Compatibility
    artist_match = True
    artist_reason = "compatible"
    if sel_artist and playing_artist:
        c_sel_art = sel_artist.lower().strip()
        c_play_art = playing_artist.lower().strip()
        w_art_sim = words_similarity(c_sel_art, c_play_art)
        art_seq = SequenceMatcher(None, c_sel_art, c_play_art).ratio()
        if w_art_sim >= 0.60 or (art_seq >= 0.70 and w_art_sim > 0.0):
            artist_match = True
            artist_reason = "matched"
        else:
            artist_match = False
            artist_reason = f"artist mismatch: expected '{sel_artist}', playing '{playing_artist}'"

    # Overall Match Decision
    if not artist_match:
        details = {
            "expected_title": sel_title,
            "expected_artist": sel_artist,
            "actual_title": playing_title,
            "actual_artist": playing_artist,
            "title_similarity": round(title_sim, 2),
            "artist_match": False,
            "result": "FAIL",
            "reason": artist_reason,
        }
        return False, "ARTIST_MISMATCH", details

    if title_sim >= 0.65:
        details = {
            "expected_title": sel_title,
            "expected_artist": sel_artist,
            "actual_title": playing_title,
            "actual_artist": playing_artist,
            "title_similarity": round(title_sim, 2),
            "artist_match": artist_match,
            "result": "PASS",
            "reason": "title and artist compatible",
        }
        return True, "VERIFIED", details
    else:
        details = {
            "expected_title": sel_title,
            "expected_artist": sel_artist,
            "actual_title": playing_title,
            "actual_artist": playing_artist,
            "title_similarity": round(title_sim, 2),
            "artist_match": artist_match,
            "result": "FAIL",
            "reason": f"title similarity too low ({title_sim:.2f})",
        }
        return False, "TITLE_MISMATCH", details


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
            query_type=intent.get("query_type"),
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

    # Rank with preference for requested type and matching artist
    def candidate_rank_key(c: SpotifySearchResult):
        type_match = 1 if c.result_type == preferred_type else 0
        art_match = 0
        if query_artist and c.artist:
            if query_artist.lower() in c.artist.lower() or c.artist.lower() in query_artist.lower():
                art_match = 1
        track_pref = 1 if c.result_type == SpotifyResultType.TRACK else 0
        return (type_match, art_match, c.match_score, track_pref)

    candidates.sort(key=candidate_rank_key, reverse=True)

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
    "clean_metadata_title",
    "is_container_title",
    "parse_spotify_window_title",
    "compute_match_score",
    "select_search_result",
    "match_playback_metadata",
    "analyze_and_rank_results",
]
