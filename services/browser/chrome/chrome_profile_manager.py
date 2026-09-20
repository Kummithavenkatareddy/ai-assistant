"""
Chrome profile manager.
Deterministically discovers profiles from Chrome User Data Local State,
detects the Profile Chooser, matches requested profile names, and stores preferences.
"""

from __future__ import annotations

import os
import json
from typing import Dict, Any, List, Optional
from logs.logger import logger


class ChromeProfileManager:
    """Manages Chrome profile discovery, profile chooser detection, matching, and preference persistence."""

    PROFILE_NOT_FOUND = "PROFILE_NOT_FOUND"

    def __init__(self, preference_file: Optional[str] = None) -> None:
        self.preference_file = preference_file or os.path.join(
            os.path.expanduser("~"), ".buddy", "browser_profile_preference.json"
        )
        self._profiles_cache: Optional[Dict[str, Dict[str, Any]]] = None

    def get_user_data_dir(self) -> str:
        """Returns the Chrome User Data directory path."""
        local_app_data = os.getenv("LOCALAPPDATA", "")
        return os.path.join(local_app_data, r"Google\Chrome\User Data")

    def get_local_state_path(self) -> str:
        """Returns the path to Chrome's Local State file."""
        return os.path.join(self.get_user_data_dir(), "Local State")

    def get_available_profiles(self, refresh: bool = False) -> Dict[str, Dict[str, Any]]:
        """
        Parses Local State to enumerate all available Chrome profiles.
        Returns:
            Dict mapping directory key (e.g. 'Profile 1') to metadata:
            {
                "name": "venkatareddy",
                "user_name": "venkatareddykummitha91@gmail.com",
                "gaia_name": "...",
                "directory": "Profile 1"
            }
        """
        if self._profiles_cache and not refresh:
            return self._profiles_cache

        local_state_path = self.get_local_state_path()
        profiles: Dict[str, Dict[str, Any]] = {}

        if not os.path.isfile(local_state_path):
            logger.debug(f"[ChromeProfileManager] Local State file not found at {local_state_path}")
            return profiles

        try:
            with open(local_state_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            info_cache = data.get("profile", {}).get("info_cache", {})
            for dir_key, info in info_cache.items():
                name = str(info.get("name", dir_key)).strip()
                user_name = str(info.get("user_name", "")).strip()
                gaia_name = str(info.get("gaia_name", "")).strip()

                profiles[dir_key] = {
                    "directory": dir_key,
                    "name": name,
                    "user_name": user_name,
                    "gaia_name": gaia_name,
                    "is_using_default_name": bool(info.get("is_using_default_name", False)),
                }

            self._profiles_cache = profiles
            logger.info(f"[ChromeProfileManager] Discovered {len(profiles)} Chrome profiles: {[p['name'] for p in profiles.values()]}")
        except Exception as exc:
            logger.warning(f"[ChromeProfileManager] Error parsing Chrome Local State: {exc}")

        return profiles

    def get_profile_names_list(self) -> List[str]:
        """Returns a list of human-readable profile display names."""
        profiles = self.get_available_profiles()
        return [p["name"] for p in profiles.values() if p.get("name")]

    def match_profile(self, query: str) -> Optional[Dict[str, Any]]:
        """
        Matches a user's spoken or specified profile name to an exact profile directory.
        Supports:
        - Exact match to name (e.g. 'Work', 'college')
        - Substring match (e.g. 'reddy' -> 'venkatareddy', 'personal' -> 'venkatareddy')
        - Email match (e.g. user says their email username)
        - Directory key match ('Profile 1', 'Default')
        Returns None if not found or ambiguous without clear match.
        """
        if not query or not str(query).strip():
            return None

        q = str(query).lower().strip()
        # Strip common wrapper phrases
        for prefix in ("use ", "open with ", "profile ", "the "):
            if q.startswith(prefix):
                q = q[len(prefix):].strip()
        if q.endswith(" profile"):
            q = q[:-8].strip()

        profiles = self.get_available_profiles()
        if not profiles:
            return None

        # 1. Exact directory match
        for dir_key, info in profiles.items():
            if dir_key.lower() == q:
                return info

        # 2. Exact name match
        for dir_key, info in profiles.items():
            if info["name"].lower() == q:
                return info

        # 3. Known personal / alias resolution
        # If user asks for 'personal' or 'reddy', matches venkatareddy
        if q in ("personal", "reddy", "venkat"):
            for dir_key, info in profiles.items():
                name_low = info["name"].lower()
                if "venkat" in name_low or "reddy" in name_low:
                    return info

        # 4. Substring match
        candidates = []
        for dir_key, info in profiles.items():
            name_low = info["name"].lower()
            user_low = info["user_name"].lower()
            if q in name_low or q in user_low:
                candidates.append(info)

        if len(candidates) == 1:
            return candidates[0]
        elif len(candidates) > 1:
            # Prefer exact substring in name over email
            name_matches = [c for c in candidates if q in c["name"].lower()]
            if len(name_matches) == 1:
                return name_matches[0]

        return None

    def is_profile_chooser_visible(self, window_title: str) -> bool:
        """
        Determines if Chrome is currently displaying the profile chooser window.
        """
        t = window_title.lower().strip()
        if not t:
            return False
        if "who's using chrome" in t or "whos using chrome" in t:
            return True
        if t in ("google chrome", "chrome") and not any(sep in t for sep in ("-", "—", ":")):
            return True
        return False

    def get_default_profile(self) -> Optional[str]:
        """Reads persisted default profile directory preference."""
        if not os.path.isfile(self.preference_file):
            return None
        try:
            with open(self.preference_file, "r", encoding="utf-8") as f:
                pref = json.load(f)
                return pref.get("default_profile")
        except Exception:
            return None

    def set_default_profile(self, profile_dir: str) -> bool:
        """Persists the user's default profile directory preference."""
        try:
            os.makedirs(os.path.dirname(self.preference_file), exist_ok=True)
            with open(self.preference_file, "w", encoding="utf-8") as f:
                json.dump({"default_profile": profile_dir}, f, indent=2)
            logger.info(f"[ChromeProfileManager] Saved default profile preference: {profile_dir}")
            return True
        except Exception as exc:
            logger.warning(f"[ChromeProfileManager] Failed to save profile preference: {exc}")
            return False
