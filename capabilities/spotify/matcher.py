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
    "spotify", "song", "songs", "music", "track", "tracks", "my"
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


GENRE_COLLECTION_REGEX = (
    r'\b(?:telugu|hindi|tamil|punjabi|english|malayalam|kannada|bhojpuri|bengali|marathi|'
    r'bollywood|party|sad|love|romantic|workout|gym|dance|relaxing|chill|sleep|study|'
    r'rock|pop|jazz|lofi|folk|devotional|classical|acoustic|retro|trending|viral|'
    r'top|latest|new|old|best|90s|80s|2000s)\s+(?:songs|music|hits|tracks|tunes)\b'
)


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

    if re.search(r'\b(?:playlists?|my\s+playlist|mix|mixes|my\s+mix)\b', clean_q) or re.search(GENRE_COLLECTION_REGEX, clean_q):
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
    """
    Cleans up search query while preserving core track/artist/playlist intent.
    Separates user intent wrappers (play, song, track, playlist, on spotify)
    from substantive title/artist content words.
    """
    if not query:
        return ""
    q = query.strip().strip('"\'')

    # 1. Strip leading commands / intent prefixes:
    q = re.sub(
        r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to|stream|open|put\s+on)\s+(?:the\s+)?(?:song|track)(?:\s+(?:of|called|named))?\s+',
        '',
        q,
        flags=re.IGNORECASE
    ).strip()
    q = re.sub(
        r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to|stream|open|put\s+on)\s+(?:the\s+)?(?:album|playlist)\s+',
        '',
        q,
        flags=re.IGNORECASE
    ).strip()
    q = re.sub(
        r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to|stream|open|put\s+on)\s+(?:my\s+)?',
        '',
        q,
        flags=re.IGNORECASE
    ).strip()
    q = re.sub(
        r'^(?:the\s+)?(?:song|track)(?:\s+(?:of|called|named))?\s+',
        '',
        q,
        flags=re.IGNORECASE
    ).strip()
    if re.search(r'\b(?:playlist|playlists)\b', q, re.I):
        q = re.sub(r'^my\s+', '', q, flags=re.I).strip()

    # 2. Strip trailing platform indicator:
    q = re.sub(r'\s+(?:on|in)\s+spotify$', '', q, flags=re.IGNORECASE).strip()

    # 3. Guard generic requests: do NOT strip if generic words are the entire query
    if q.lower() in (
        "song", "songs", "music", "tracks", "track", "something",
        "any song", "some songs", "some music", "a song"
    ):
        return q.rstrip(".!?,;:")

    # 4. Strip trailing intent wrappers if substantive content precedes it:
    # e.g. "I wanna be song" -> "I wanna be"
    # "yeshanagula song" -> "yeshanagula"
    # "telugu melodies playlist" -> "telugu melodies"
    # "the album animal" -> "animal"
    q = re.sub(r'\s+(?:playlist|playlists)$', '', q, flags=re.IGNORECASE).strip()
    q = re.sub(r'\s+(?:album|albums)$', '', q, flags=re.IGNORECASE).strip()
    q = re.sub(r'\s+(?:song|track)$', '', q, flags=re.IGNORECASE).strip()

    q = q.rstrip(".!?,;:")
    return q


def parse_query_intent(query: str) -> Dict[str, Any]:
    """
    Deterministically extracts structured intent from user query:
    Preserves original utterance, normalized content query, and content type.
    e.g.:
      "play I wanna be" -> TRACK intent (title='I wanna be')
      "play I wanna be song" -> TRACK intent (title='I wanna be')
      "play the song I wanna be yours" -> TRACK intent (title='I wanna be yours')
      "play my Telugu melodies playlist" -> PLAYLIST intent (title='Telugu melodies')
      "play the album Animal" -> ALBUM intent (title='Animal')
      "play songs by Anirudh" -> TRACK intent (artist='Anirudh', is_collection=True)
      "play songs" -> GENERIC_MUSIC_REQUEST
    """
    raw_utterance = str(query or "").strip()
    clean_q = normalize_query(raw_utterance)
    raw_lower = raw_utterance.lower()
    clean_lower = clean_q.lower()
    q_type = classify_spotify_query(raw_utterance)

    # 0. Generic Music Request (e.g. "play songs", "play music", "play something")
    if q_type == SpotifyQueryType.GENERIC_MUSIC_REQUEST or clean_lower in (
        "songs", "some songs", "music", "some music", "something",
        "a song", "any song", "tracks", "some tracks"
    ):
        return {
            "utterance": raw_utterance,
            "raw_utterance": raw_utterance,
            "normalized_query": clean_q,
            "query": clean_q,
            "title": clean_q,
            "query_type": SpotifyQueryType.GENERIC_MUSIC_REQUEST,
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.TRACK,
            "is_collection": False,
            "is_generic": True,
        }

    # 1. Explicit Playlist / Mix Intent
    if re.search(r'\b(?:playlists?|my\s+playlist|mix|mixes|my\s+mix)\b', raw_lower) or re.search(r'\b(?:playlists?|mix|mixes)\b', clean_lower):
        target_name = re.sub(
            r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to|open)?\s*(?:my\s+|the\s+)?',
            '',
            raw_utterance,
            flags=re.I
        ).strip()
        target_name = re.sub(r'\b(?:playlist|playlists|mix|mixes|on\s+spotify|in\s+spotify)\b', '', target_name, flags=re.I).strip()
        final_target = target_name or clean_q
        return {
            "utterance": raw_utterance,
            "raw_utterance": raw_utterance,
            "normalized_query": final_target,
            "query": final_target,
            "title": final_target,
            "query_type": SpotifyQueryType.PLAYLIST_QUERY,
            "requested_type": SpotifyResultType.PLAYLIST,
            "preferred_type": SpotifyResultType.PLAYLIST,
            "is_collection": True,
        }

    # 1b. Genre / Language / Mood Collection Intent (e.g. "play Telugu songs", "play Hindi songs", "play party songs")
    is_explicit_track = bool(
        re.search(r'\b(?:the\s+)?(?:song|track)\b', raw_lower)
        and not re.search(r'\b(?:album|playlist)\b', raw_lower)
    )
    if not is_explicit_track and (re.search(GENRE_COLLECTION_REGEX, raw_lower) or re.search(GENRE_COLLECTION_REGEX, clean_lower)):
        return {
            "utterance": raw_utterance,
            "raw_utterance": raw_utterance,
            "normalized_query": clean_q,
            "query": clean_q,
            "title": clean_q,
            "query_type": SpotifyQueryType.PLAYLIST_QUERY,
            "requested_type": SpotifyResultType.PLAYLIST,
            "preferred_type": SpotifyResultType.PLAYLIST,
            "is_collection": True,
            "is_genre": True,
        }

    # 2. Explicit Album Intent
    if re.search(r'\b(?:the\s+)?albums?\b', raw_lower):
        target_name = re.sub(
            r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to|open)?\s*(?:the\s+)?(?:album|albums)?\s*',
            '',
            raw_utterance,
            flags=re.I
        ).strip()
        target_name = re.sub(r'\b(?:album|albums|on\s+spotify|in\s+spotify)\b', '', target_name, flags=re.I).strip()
        final_target = target_name or clean_q
        return {
            "utterance": raw_utterance,
            "raw_utterance": raw_utterance,
            "normalized_query": final_target,
            "query": final_target,
            "title": final_target,
            "query_type": SpotifyQueryType.ALBUM_QUERY,
            "requested_type": SpotifyResultType.ALBUM,
            "preferred_type": SpotifyResultType.ALBUM,
            "is_collection": True,
        }

    # 3. Explicit Artist Intent (e.g. "play artist Anirudh")
    if re.match(r'^(?:the\s+)?artists?\s+(.+)$', clean_lower) or re.search(r'\bartist\s+(.+)$', raw_lower):
        m_art = re.search(r'(?:the\s+)?artists?\s+(.+)$', raw_utterance, re.I)
        target_name = m_art.group(1).strip() if m_art else clean_q
        target_name = re.sub(r'\s+(?:on|in)\s+spotify$', '', target_name, flags=re.I).strip()
        return {
            "utterance": raw_utterance,
            "raw_utterance": raw_utterance,
            "normalized_query": target_name,
            "query": target_name,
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
        target_t = title_part or artist_name
        return {
            "utterance": raw_utterance,
            "raw_utterance": raw_utterance,
            "normalized_query": target_t,
            "query": target_t,
            "title": target_t,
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
            "utterance": raw_utterance,
            "raw_utterance": raw_utterance,
            "normalized_query": movie_or_album,
            "query": movie_or_album,
            "title": movie_or_album,
            "album": movie_or_album,
            "query_type": SpotifyQueryType.SPECIFIC_TRACK_QUERY,
            "requested_type": SpotifyResultType.TRACK,
            "preferred_type": SpotifyResultType.ALBUM,
            "is_collection": True,
        }

    # 6. Default: Specific Song / Track request
    return {
        "utterance": raw_utterance,
        "raw_utterance": raw_utterance,
        "normalized_query": clean_q,
        "query": clean_q,
        "title": clean_q,
        "query_type": SpotifyQueryType.SPECIFIC_TRACK_QUERY,
        "requested_type": SpotifyResultType.TRACK,
        "preferred_type": SpotifyResultType.TRACK,
        "is_collection": False,
    }


def _try_laya_spotify_classification(utterance: str) -> Optional[str]:
    """
    Targeted Laya classification fallback for ambiguous requests.
    Returns 'TRACK', 'PLAYLIST', 'ALBUM', or 'ARTIST', or None if unavailable/uncertain.
    """
    try:
        from interaction.routing.laya_classifier import get_laya_intent_classifier
        clf = get_laya_intent_classifier()
        if not clf or not clf.is_available or not hasattr(clf, "_agent") or not clf._agent:
            return None

        questions = {
            "content_type": {
                "type": "choice",
                "instructions": "Classify the music request into exactly one category:",
                "criteria": {
                    "TRACK": "A request to play a specific song, track, or music title.",
                    "PLAYLIST": "A request to play a playlist, compilation, or genre/mood collection.",
                    "ALBUM": "A request to play a full album.",
                    "ARTIST": "A request to play an artist or discography.",
                }
            }
        }
        with clf._lock:
            raw_res = clf._agent.predict(state=utterance, questions=questions)
        answers = raw_res.get("answers", {})
        ans = answers.get("content_type", {})
        choice = str(ans.get("choice") or "").upper()
        conf = float(ans.get("confidence") or 0.0)
        if choice in ("TRACK", "PLAYLIST", "ALBUM", "ARTIST") and conf >= 0.65:
            return choice
    except Exception as exc:
        logger.debug(f"[matcher] Laya classification fallback skipped: {exc}")
    return None


def parse_spotify_intent(utterance: str) -> Dict[str, Any]:
    """
    Authoritative deterministic Spotify intent parser with targeted Laya fallback.
    Separates:
      - open_spotify: bool (whether the user requested application opening)
      - play_mode: 'GENERIC' | 'TRACK' | 'PLAYLIST' | 'ARTIST' | 'ALBUM' | None
      - content_query: str (meaningful content words after removing command phrases)
      - artist_constraint: str (an artist only when the user supplied one)
      - original_utterance: str (untouched user request)
      - decision_source: 'REGEX_RULES' | 'LAYA_FALLBACK'
      - fallback_reason: str
    """
    raw_utterance = str(utterance or "").strip()
    if not raw_utterance:
        return {
            "open_spotify": False,
            "play_mode": None,
            "content_query": "",
            "artist_constraint": "",
            "original_utterance": "",
            "decision_source": "REGEX_RULES",
            "fallback_reason": "empty_input",
        }

    # Normalize addressing (e.g. "Hey Sam, ...")
    clean = raw_utterance
    m_prefix = re.match(r'^(?:hey|hi|hello|ok|okay)?\s*\bsam\b[,:\s]+\s*', clean, re.I)
    if m_prefix:
        clean = clean[m_prefix.end():].strip()
    m_suffix = re.search(r'[,:\s]+\s*(?:hey|hi|hello|ok|okay)?\s*\bsam\b[.!?]*$', clean, re.I)
    if m_suffix:
        clean = clean[:m_suffix.start()].strip()

    clean_lower = clean.lower().strip().rstrip(".!?")

    # 1. Open-only requests
    # e.g. "open spotify", "launch spotify", "start spotify"
    open_only_patterns = {
        "open spotify", "launch spotify", "start spotify"
    }
    if clean_lower in open_only_patterns:
        logger.info(f"[parse_spotify_intent] Regex matched open-only Spotify request: '{raw_utterance}'")
        return {
            "open_spotify": True,
            "play_mode": None,
            "content_query": "",
            "artist_constraint": "",
            "original_utterance": raw_utterance,
            "decision_source": "REGEX_RULES",
            "fallback_reason": "",
        }

    # Check if request has an open component combined with playback
    # e.g. "open spotify and play songs", "launch spotify then play dude"
    has_open = bool(re.search(r'\b(?:open|launch|start)\s+spotify\b', clean_lower))

    # Strip the open command prefix if present
    # e.g. "open spotify and play songs" -> "play songs"
    playback_part = re.sub(r'^(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s*', '', clean, flags=re.I).strip()
    pb_lower = playback_part.lower().rstrip(".!?")

    # Strip platform indicator suffix: "on spotify", "in spotify"
    pb_content = re.sub(r'\s+(?:on|in)\s+spotify$', '', playback_part, flags=re.I).strip()
    pb_content_lower = pb_content.lower().rstrip(".!?")

    # 2. Generic playback requests
    # e.g. "play songs", "play music", "play some songs", "open spotify and play songs"
    GENERIC_PLAYBACK_PHRASES = {
        "play songs", "play music", "play some songs", "play some music",
        "play something", "play a song", "play any song", "start music",
        "put on music", "put on some music", "songs", "music", "some songs",
        "some music", "tracks", "some tracks", "play", "resume"
    }
    if pb_content_lower in GENERIC_PLAYBACK_PHRASES or pb_lower in GENERIC_PLAYBACK_PHRASES:
        logger.info(f"[parse_spotify_intent] Regex matched generic playback: '{raw_utterance}'")
        return {
            "open_spotify": has_open,
            "play_mode": "GENERIC",
            "content_query": "",
            "artist_constraint": "",
            "original_utterance": raw_utterance,
            "decision_source": "REGEX_RULES",
            "fallback_reason": "",
        }

    # 3. Explicit Playlist / Genre collection
    # e.g. "play Telugu songs", "play Telugu songs playlist", "play rock mix", "play my workout playlist"
    is_explicit_playlist = bool(re.search(r'\b(?:playlists?|my\s+playlist|mix|mixes|my\s+mix)\b', pb_content_lower))
    is_genre_collection = bool(re.search(GENRE_COLLECTION_REGEX, pb_content_lower))

    if is_explicit_playlist or is_genre_collection:
        q_norm = normalize_query(pb_content)
        target_name = re.sub(
            r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to|open)?\s*(?:my\s+|the\s+)?',
            '',
            pb_content,
            flags=re.I
        ).strip()
        target_name = re.sub(r'\b(?:playlist|playlists|mix|mixes|on\s+spotify|in\s+spotify)\b', '', target_name, flags=re.I).strip()
        final_query = target_name or q_norm
        logger.info(f"[parse_spotify_intent] Regex matched playlist intent: '{final_query}' from '{raw_utterance}'")
        return {
            "open_spotify": has_open,
            "play_mode": "PLAYLIST",
            "content_query": final_query,
            "artist_constraint": "",
            "original_utterance": raw_utterance,
            "decision_source": "REGEX_RULES",
            "fallback_reason": "",
        }

    # 4. Explicit Album Intent
    # e.g. "play the album Thriller", "play album Animal"
    if re.search(r'\b(?:the\s+)?albums?\b', pb_content_lower):
        album_name = re.sub(
            r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to|open)?\s*(?:the\s+)?(?:album|albums)?\s*',
            '',
            pb_content,
            flags=re.I
        ).strip()
        album_name = re.sub(r'\b(?:album|albums)\b', '', album_name, flags=re.I).strip()
        final_query = album_name or normalize_query(pb_content)
        logger.info(f"[parse_spotify_intent] Regex matched album intent: '{final_query}' from '{raw_utterance}'")
        return {
            "open_spotify": has_open,
            "play_mode": "ALBUM",
            "content_query": final_query,
            "artist_constraint": "",
            "original_utterance": raw_utterance,
            "decision_source": "REGEX_RULES",
            "fallback_reason": "",
        }

    # 5. Explicit Artist Intent
    # e.g. "play artist Anirudh"
    if re.search(r'\b(?:the\s+)?artists?\s+(.+)$', pb_content_lower):
        m_art = re.search(r'\b(?:the\s+)?artists?\s+(.+)$', pb_content, re.I)
        artist_name = m_art.group(1).strip() if m_art else normalize_query(pb_content)
        logger.info(f"[parse_spotify_intent] Regex matched artist intent: '{artist_name}' from '{raw_utterance}'")
        return {
            "open_spotify": has_open,
            "play_mode": "ARTIST",
            "content_query": artist_name,
            "artist_constraint": artist_name,
            "original_utterance": raw_utterance,
            "decision_source": "REGEX_RULES",
            "fallback_reason": "",
        }

    # 6. Song with Artist constraint
    # e.g. "play [song name] by [artist]", "play songs by [artist]"
    m_by = re.search(r'\s+(?:by|from)\s+(.+)$', pb_content, re.I)
    if m_by:
        artist_name = m_by.group(1).strip()
        title_part = pb_content[:m_by.start()].strip()
        title_clean = re.sub(r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to)\s+(?:the\s+)?(?:songs?\s+)?', '', title_part, flags=re.I).strip()
        title_clean = normalize_query(title_clean)
        # If no specific title given (e.g. "play songs by Anirudh"), query is the artist
        final_title = title_clean or artist_name
        logger.info(f"[parse_spotify_intent] Regex matched track-with-artist intent: '{final_title}' by '{artist_name}'")
        return {
            "open_spotify": has_open,
            "play_mode": "TRACK",
            "content_query": final_title,
            "artist_constraint": artist_name,
            "original_utterance": raw_utterance,
            "decision_source": "REGEX_RULES",
            "fallback_reason": "",
        }

    # 7. Standard track playback request
    # e.g. "play dude", "play I wanna be", "play the song Yeshanagula"
    m_play = re.match(r'^(?:can\s+you\s+)?(?:please\s+)?(?:play|listen\s+to)\s+(.+)$', pb_content, re.I)
    if m_play:
        track_query = m_play.group(1).strip()
        track_clean = normalize_query(track_query)
        if track_clean and track_clean.lower() not in ("songs", "music", "spotify"):
            logger.info(f"[parse_spotify_intent] Regex matched track intent: '{track_clean}' from '{raw_utterance}'")
            return {
                "open_spotify": has_open,
                "play_mode": "TRACK",
                "content_query": track_clean,
                "artist_constraint": "",
                "original_utterance": raw_utterance,
                "decision_source": "REGEX_RULES",
                "fallback_reason": "",
            }

    # 8. Targeted Laya Fallback: If deterministic rules cannot classify
    # Only invoke Laya when routine regex rules could not conclusively parse
    laya_mode = _try_laya_spotify_classification(raw_utterance)
    if laya_mode:
        clean_q = normalize_query(pb_content)
        logger.info(f"[parse_spotify_intent] Laya classifier resolved intent: mode={laya_mode} query='{clean_q}'")
        return {
            "open_spotify": has_open,
            "play_mode": laya_mode,
            "content_query": clean_q,
            "artist_constraint": "",
            "original_utterance": raw_utterance,
            "decision_source": "LAYA_FALLBACK",
            "fallback_reason": "ambiguous_natural_language_phrase",
        }

    # Final fallback to TRACK
    clean_fallback = normalize_query(pb_content)
    logger.info(f"[parse_spotify_intent] Default regex fallback to TRACK: query='{clean_fallback}'")
    return {
        "open_spotify": has_open,
        "play_mode": "TRACK",
        "content_query": clean_fallback,
        "artist_constraint": "",
        "original_utterance": raw_utterance,
        "decision_source": "REGEX_RULES",
        "fallback_reason": "default_track_fallback",
    }


MODIFIER_SUFFIX_REGEX = re.compile(
    r'\b(?:orchestral\s+suite|side\s+[a-z0-9]+(?:\s*\(original\s+score\))?|original\s+score|score|karaoke|instrumental|bgm|soundtrack|theme)\b',
    re.IGNORECASE
)


def clean_metadata_title(title: str) -> str:
    """
    Cleans metadata suffixes, feature tags, audio/video tags, remaster tags,
    language annotations, and soundtrack annotations while preserving the core song title.
    Examples:
      "Love (feat. Gwen Stefani)" -> "Love"
      "Love [Official Audio]" -> "Love"
      "Love - Remastered" -> "Love"
      "Dude (From 'Aavesham')" -> "Dude"
      "Dude – Orchestral Suite" -> "Dude"
      "Dude - Side A (Original Score)" -> "Dude"
      "Bagundhi Po - Sid Sriram" -> "Bagundhi Po"
      "Yeshanagula (From 'The Paradise') (Telugu)" -> "Yeshanagula"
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
        r'\s*[\(\[]\s*(?:live|acoustic|radio\s+edit|single\s+version|full\s+song|version|original\s+version)[^\)\]]*[\)\]]',
        r'\s*[\(\[]\s*(?:original\s+score|original\s+soundtrack|score|orchestral\s+suite|karaoke|instrumental|bgm|theme)[^\)\]]*[\)\]]',
        r'\s*[\(\[]\s*(?:telugu|tamil|hindi|kannada|malayalam|punjabi|marathi|bengali|english)\s*[\)\]]',
        r'\s*[-–—]\s*(?:orchestral\s+suite|side\s+[a-z0-9]+(?:\s*\(original\s+score\))?|original\s+score|score|karaoke|instrumental|bgm|soundtrack|theme|audio).*$',
        r'\s*[-–—]\s*(?:remastered|remaster|\d{4}\s+remaster|live|official\s+audio).*$',
    ]
    for _ in range(3):
        old_t = t
        for pat in patterns:
            t = re.sub(pat, '', t, flags=re.IGNORECASE)
        t = re.sub(r'[\s\-–—:]+$', '', t).strip()
        if t == old_t:
            break

    return t or title.strip()


def is_container_title(title: str) -> bool:
    """Checks if a title indicates a playlist, mix, radio, or collection container."""
    if not title:
        return False
    t = title.lower()
    return bool(
        re.search(
            r'\b(?:mix|mixes|daily\s+mix|playlist|playlists|radio|station|compilation|collection|greatest\s+hits|best\s+of|top\s+songs|top\s+hits|all\s+songs|viral\s+trending|this\s+is|discover\s+weekly|release\s+radar|love\s+songs|party\s+songs|workout\s+songs|sad\s+songs|hits\s+\d{4})\b',
            t
        )
        or "by spotify" in t
        or "songs by spotify" in t
    )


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
    candidate_index: int = -1,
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
    if c_raw == q_raw:
        base_score = 1.0
    elif c_clean == q_clean:
        base_score = 0.94
    elif re.match(rf"^{re.escape(q_clean)}\s*[\(\-–—]", c_raw):
        base_score = 0.92
    elif (
        c_clean.startswith(q_clean)
        and (len(c_clean) == len(q_clean) or c_clean[len(q_clean):len(q_clean)+1] in (" ", "-", "–", "—", "(", ":", "[", "/"))
    ):
        len_ratio = min(len(c_clean), len(q_clean)) / max(len(c_clean), len(q_clean))
        if len_ratio >= 0.75:
            base_score = 0.95
        else:
            seq_score = SequenceMatcher(None, c_clean, q_clean).ratio()
            # Partial title match: candidate begins with full query phrase on a word boundary
            base_score = max(0.85, 0.92 * len_ratio, seq_score)
    elif (
        q_clean.startswith(c_clean)
        and (len(q_clean) == len(c_clean) or q_clean[len(c_clean):len(c_clean)+1] in (" ", "-", "–", "—", "(", ":", "[", "/"))
    ):
        len_ratio = min(len(c_clean), len(q_clean)) / max(len(c_clean), len(q_clean))
        seq_score = SequenceMatcher(None, c_clean, q_clean).ratio()
        base_score = max(0.85, 0.92 * len_ratio, seq_score)
    elif re.search(rf"\b{re.escape(q_clean)}\b", c_clean):
        # Query appears as complete consecutive phrase inside candidate title
        seq_score = SequenceMatcher(None, c_clean, q_clean).ratio()
        base_score = max(0.82, seq_score)
    else:
        # Token salience match
        q_tokens = set(re.findall(r'\b[a-z0-9]+\b', q_clean)) - SPOTIFY_NOISE_WORDS
        c_tokens = set(re.findall(r'\b[a-z0-9]+\b', c_clean)) - SPOTIFY_NOISE_WORDS

        if q_tokens and c_tokens:
            overlap = len(q_tokens & c_tokens) / len(q_tokens)
        else:
            overlap = 0.0

        seq_score = SequenceMatcher(None, c_clean, q_clean).ratio()
        if overlap == 1.0 and q_tokens:
            base_score = max(0.85, seq_score)
        else:
            base_score = max(overlap * 0.9, seq_score)

    score = base_score

    # Penalize secondary variants / modifier suffixes (orchestral suite, side a, score, karaoke, instrumental, bgm)
    # when the query itself did not request them.
    if MODIFIER_SUFFIX_REGEX.search(candidate_title) and not MODIFIER_SUFFIX_REGEX.search(query):
        score = score * 0.88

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

    # Symmetrically enforce domain type matching
    if preferred_type == SpotifyResultType.TRACK:
        if candidate_type in (SpotifyResultType.PLAYLIST, SpotifyResultType.ALBUM, SpotifyResultType.PODCAST) or is_container_title(candidate_title):
            score = min(score, 0.40)
    elif preferred_type == SpotifyResultType.PLAYLIST:
        if candidate_type == SpotifyResultType.TRACK and not is_container_title(candidate_title):
            score = min(score, 0.40)
        elif candidate_type == SpotifyResultType.PLAYLIST or is_container_title(candidate_title):
            score = min(1.0, score + 0.10)
    elif preferred_type == SpotifyResultType.ALBUM:
        if candidate_type == SpotifyResultType.TRACK and not is_container_title(candidate_title):
            score = min(score, 0.40)
        elif candidate_type == SpotifyResultType.ALBUM:
            score = min(1.0, score + 0.10)
    elif preferred_type == SpotifyResultType.ARTIST:
        if candidate_type == SpotifyResultType.ARTIST:
            score = min(1.0, score + 0.10)

    # Bonus if candidate title starts with the primary query token
    salient_q = [t for t in re.findall(r'\b[a-z0-9]+\b', q_clean) if t not in SPOTIFY_NOISE_WORDS]
    primary_token = salient_q[0] if salient_q else (q_clean.split()[0] if q_clean else "")
    if primary_token and c_clean.startswith(primary_token):
        score = min(1.0, score + 0.05)

    # Spotify Top Result bonus: if candidate was Spotify's top result (index 0) and score is solid
    # and no conflicting artist was requested
    if candidate_index == 0 and not query_artist and base_score >= 0.75:
        score = min(1.0, score + 0.08)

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
            candidate_index=c.index,
        )
        c.matched = (c.match_score >= 0.60)

    MIN_SELECTION_SCORE = 0.60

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
                    if art_cand[0].match_score >= MIN_SELECTION_SCORE and art_cand[0].matched:
                        return art_cand[0], "OK"
                    return None, SPOTIFY_TRACK_NOT_FOUND

        if not track_candidates:
            return None, SPOTIFY_TRACK_NOT_FOUND

        def track_sort_key(c: SpotifySearchResult):
            art_match = 0
            if query_artist and c.artist:
                if query_artist.lower() in c.artist.lower() or c.artist.lower() in query_artist.lower():
                    art_match = 1
            has_real_uri = 1 if (c.uri and c.uri.startswith("spotify:track:")) else 0
            # If no artist constraint was requested by the user, Spotify's top result (index 0) has high prominence
            top_result_bonus = 0.12 if (c.index == 0 and not query_artist and c.match_score >= 0.75) else 0.0
            is_clean_track = 0 if MODIFIER_SUFFIX_REGEX.search(c.title) else 1
            exact_title = 1 if c.title.lower().strip() == target_q.lower().strip() else 0
            effective_score = min(1.0, c.match_score + top_result_bonus)
            return (art_match, is_clean_track, has_real_uri, effective_score, -c.index)

        track_candidates.sort(key=track_sort_key, reverse=True)
        best_track = track_candidates[0]

        if not is_collection:
            if best_track.match_score < MIN_SELECTION_SCORE or not best_track.matched:
                logger.info(
                    f"[select_search_result] Best candidate '{best_track.title}' score {best_track.match_score:.2f} "
                    f"below threshold {MIN_SELECTION_SCORE} for query '{target_q}'"
                )
                return None, SPOTIFY_TRACK_NOT_FOUND
        else:
            best_track.matched = True

        # Check ambiguity only when results are genuinely indistinguishable
        # Thirty results do not automatically mean ambiguity; they are candidates for ranking.
        # Spotify's top result (index 0) with a decisive score is selected directly.
        if not is_collection and len(track_candidates) >= 2:
            r0 = track_candidates[0]
            r1 = track_candidates[1]

            # Genuine ambiguity: two different artists with the exact same raw title and no user artist constraint
            is_same_title_diff_artist = bool(
                r0.artist and r1.artist
                and r0.artist.lower().strip() != r1.artist.lower().strip()
                and r0.title.lower().strip() == r1.title.lower().strip()
                and not query_artist
            )
            if is_same_title_diff_artist:
                logger.info(f"[select_search_result] Ambiguous tracks (same title, different artists): '{r0.title}' ({r0.artist}) vs '{r1.title}' ({r1.artist})")
                return None, SPOTIFY_AMBIGUOUS_RESULT

            exact_0 = (r0.title.lower().strip() == target_q.lower().strip())
            exact_1 = (r1.title.lower().strip() == target_q.lower().strip())

            if exact_0 and not exact_1:
                pass  # r0 is exact title match while r1 is not
            elif r0.index == 0 and r0.match_score >= 0.75 and not query_artist:
                pass  # Decisive top result!
            else:
                r0_eff = r0.match_score + (0.12 if (r0.index == 0 and not query_artist and r0.match_score >= 0.75) else 0.0)
                r1_eff = r1.match_score + (0.12 if (r1.index == 0 and not query_artist and r1.match_score >= 0.75) else 0.0)
                score_diff = abs(r0_eff - r1_eff)
                if (
                    score_diff <= 0.005
                    and r0.match_score >= 0.70
                    and (
                        r0.title.lower().strip() != r1.title.lower().strip()
                        or (r0.artist and r1.artist and r0.artist.lower().strip() != r1.artist.lower().strip() and not query_artist)
                    )
                ):
                    logger.info(f"[select_search_result] Ambiguous tracks: '{r0.title}' ({r0.artist}) vs '{r1.title}' ({r1.artist})")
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
            # Fall back to track candidates if user requested genre songs and Spotify returned tracks
            if intent.get("is_genre") or is_collection:
                track_candidates = [c for c in norm_candidates if c.result_type == SpotifyResultType.TRACK]
                if track_candidates:
                    track_candidates.sort(key=lambda c: c.match_score, reverse=True)
                    if track_candidates[0].match_score >= MIN_SELECTION_SCORE:
                        track_candidates[0].matched = True
                        return track_candidates[0], "OK"
            return None, SPOTIFY_PLAYLIST_NOT_FOUND

        playlist_candidates.sort(key=lambda c: c.match_score, reverse=True)
        if playlist_candidates[0].match_score < MIN_SELECTION_SCORE or not playlist_candidates[0].matched:
            # Fall back to track candidates if genre
            if intent.get("is_genre") or is_collection:
                track_candidates = [c for c in norm_candidates if c.result_type == SpotifyResultType.TRACK]
                if track_candidates and track_candidates[0].match_score >= MIN_SELECTION_SCORE:
                    track_candidates[0].matched = True
                    return track_candidates[0], "OK"
            logger.info(
                f"[select_search_result] Best playlist '{playlist_candidates[0].title}' score {playlist_candidates[0].match_score:.2f} "
                f"below threshold {MIN_SELECTION_SCORE} for query '{target_q}'"
            )
            return None, SPOTIFY_PLAYLIST_NOT_FOUND
        return playlist_candidates[0], "OK"

    # 3. ALBUM intent
    elif requested_type == SpotifyResultType.ALBUM:
        album_candidates = [c for c in norm_candidates if c.result_type == SpotifyResultType.ALBUM]
        if not album_candidates:
            return None, SPOTIFY_ALBUM_NOT_FOUND

        album_candidates.sort(key=lambda c: c.match_score, reverse=True)
        if album_candidates[0].match_score < MIN_SELECTION_SCORE or not album_candidates[0].matched:
            return None, SPOTIFY_ALBUM_NOT_FOUND
        return album_candidates[0], "OK"

    # 4. ARTIST intent
    elif requested_type == SpotifyResultType.ARTIST:
        artist_candidates = [c for c in norm_candidates if c.result_type == SpotifyResultType.ARTIST]
        if not artist_candidates:
            artist_candidates = [
                c for c in norm_candidates
                if (query_artist and query_artist.lower() in (c.title.lower() + " " + c.artist.lower()))
                or (target_q and target_q.lower() in (c.title.lower() + " " + c.artist.lower()))
            ]
        if not artist_candidates:
            return None, SPOTIFY_ARTIST_NOT_FOUND

        artist_candidates.sort(key=lambda c: c.match_score, reverse=True)
        if artist_candidates[0].match_score < MIN_SELECTION_SCORE or not artist_candidates[0].matched:
            return None, SPOTIFY_ARTIST_NOT_FOUND
        return artist_candidates[0], "OK"

    # Fallback to strongest matching candidate
    norm_candidates.sort(key=lambda c: c.match_score, reverse=True)
    if norm_candidates[0].match_score < MIN_SELECTION_SCORE or not norm_candidates[0].matched:
        return None, SPOTIFY_TRACK_NOT_FOUND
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

    # PLAYLIST / ALBUM / ARTIST / COLLECTION: Active playback of any track from the collection is valid
    if sel_type in ("PLAYLIST", "ALBUM", "ARTIST") or sel_dict.get("is_collection") or sel_dict.get("is_genre"):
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

        sel_artists = [a.strip() for a in re.split(r'[,&]|\bfeat\.?\b|\bft\.?\b', c_sel_art) if a.strip()]
        play_artists = [a.strip() for a in re.split(r'[,&]|\bfeat\.?\b|\bft\.?\b', c_play_art) if a.strip()]

        multi_art_match = any(
            sa in c_play_art or pa in c_sel_art or SequenceMatcher(None, sa, pa).ratio() >= 0.75
            for sa in sel_artists for pa in play_artists
        )

        if w_art_sim >= 0.60 or (art_seq >= 0.70 and w_art_sim > 0.0) or multi_art_match or (c_play_art in c_sel_art) or (c_sel_art in c_play_art):
            artist_match = True
            artist_reason = "matched"
        else:
            artist_match = False
            artist_reason = f"artist mismatch: expected '{sel_artist}', playing '{playing_artist}'"
    elif not sel_artist:
        artist_match = True
        artist_reason = "unconstrained (no artist requested)"

    # Overall Match Decision
    if not artist_match:
        details = {
            "expected_title": sel_title,
            "expected_artist": sel_artist,
            "actual_title": playing_title,
            "actual_artist": playing_artist,
            "title_similarity": round(title_sim, 2),
            "artist_match": False,
            "artist_constrained": bool(sel_artist),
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
            "artist_constrained": bool(sel_artist),
            "result": "PASS",
            "reason": "title matched" if not sel_artist else "title and artist compatible",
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
            "artist_constrained": bool(sel_artist),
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
            matched=score >= 0.60,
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
    "parse_spotify_intent",
    "clean_metadata_title",
    "is_container_title",
    "parse_spotify_window_title",
    "compute_match_score",
    "select_search_result",
    "match_playback_metadata",
    "analyze_and_rank_results",
]
