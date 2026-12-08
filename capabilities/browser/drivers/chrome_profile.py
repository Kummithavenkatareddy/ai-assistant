"""
Chrome Profile Manager for sam Phase 2.
Inspects local Chrome profiles, detects Profile Chooser screens, resolves profile ambiguity,
and tracks active session profiles without storing credentials or cookies.
"""

from __future__ import annotations

import os
import json
from typing import Optional, Dict, Any, List, Tuple
from logs.logger import logger
from capabilities.browser.drivers.chrome.chrome_profile_manager import ChromeProfileManager as CoreProfileManager


class ChromeProfileManager:
    """Manages Chrome user profile detection, matching, and chooser interaction."""

    _instance: Optional["ChromeProfileManager"] = None

    def __init__(self) -> None:
        self.core_manager = CoreProfileManager()
        self.active_session_profile: Optional[str] = None

    @classmethod
    def get(cls) -> "ChromeProfileManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def get_available_profiles(self) -> Dict[str, Dict[str, str]]:
        """
        Returns all discovered local profiles from Chrome's Local State:
        {
            "Profile 1": {"name": "Work", "user_name": "..."},
            "Profile 2": {"name": "venkatareddy", "user_name": "..."},
            ...
        }
        """
        profiles = self.core_manager.get_available_profiles()
        logger.debug(f"[BROWSER][PROFILE] Discovered {len(profiles)} Chrome profile(s)")
        return profiles

    def get_profile_names(self) -> List[str]:
        """Returns friendly names of all available Chrome profiles (e.g. ['Work', 'Reddy', 'College'])."""
        profiles = self.get_available_profiles()
        names = []
        for pinfo in profiles.values():
            name = pinfo.get("name")
            if name and name not in names:
                names.append(name)
        return names

    def match_profile(self, query: str) -> Optional[str]:
        """
        Matches a user profile query (e.g. 'work', 'reddy', 'personal', 'college')
        to the internal profile directory (e.g. 'Profile 1' or 'Default').
        Returns profile_dir string if found, None otherwise.
        """
        if not query or not query.strip():
            return None
        res = self.core_manager.match_profile(query)
        logger.info(f"[BROWSER][PROFILE] match_profile query='{query}' -> result='{res}'")
        return res

    def is_profile_chooser_visible(self, hwnd_or_title: Any) -> bool:
        """Checks if the given window or active Chrome is displaying the Profile Chooser."""
        title = ""
        if isinstance(hwnd_or_title, int):
            try:
                import win32gui
                title = win32gui.GetWindowText(hwnd_or_title)
            except Exception:
                title = ""
        elif isinstance(hwnd_or_title, str):
            title = hwnd_or_title

        is_chooser = self.core_manager.is_profile_chooser_visible(title)
        if is_chooser:
            logger.warning(f"[BROWSER][PROFILE] Chrome Profile Chooser ('Who's using Chrome?') detected on target: '{title}'!")
        return is_chooser

    def resolve_profile_decision(
        self,
        requested_profile: Optional[str] = None,
        is_chooser_open: bool = False
    ) -> Tuple[Optional[str], bool, str]:
        """
        Determines the profile to use safely.
        Returns:
            (profile_dir_or_none, is_ambiguous, clarification_prompt)
        """
        # 1. Explicit user request has highest priority
        if requested_profile:
            matched = self.match_profile(requested_profile)
            if matched:
                self.active_session_profile = matched
                logger.info(f"[BROWSER][PROFILE] Explicit profile '{requested_profile}' resolved to '{matched}'")
                return matched, False, ""
            else:
                avail = ", ".join(self.get_profile_names())
                logger.warning(f"[BROWSER][PROFILE] Requested profile '{requested_profile}' not found. Available: {avail}")
                return None, True, f"I couldn't find the '{requested_profile}' profile. Available profiles: {avail}."

        # 2. If Profile Chooser is visible and no explicit profile requested:
        # DO NOT randomly pick one! Ask the user.
        if is_chooser_open:
            avail_names = self.get_profile_names()
            avail_str = ", ".join(avail_names) if avail_names else "Work, Personal, College"
            logger.warning("[BROWSER][PROFILE] Profile chooser visible without explicit profile. Asking user.")
            return None, True, f"Chrome is asking which profile to use. Would you like to use {avail_str}?"

        # 3. Active session profile from earlier in the same conversation
        if self.active_session_profile:
            logger.info(f"[BROWSER][PROFILE] Reusing active session profile '{self.active_session_profile}'")
            return self.active_session_profile, False, ""

        # 4. Default configured profile if single profile exists or user set a default
        default_p = self.core_manager.get_default_profile()
        if default_p:
            logger.info(f"[BROWSER][PROFILE] Using default profile '{default_p}'")
            return default_p, False, ""

        # No chooser and no explicit preference: Chrome will use its current/last-used window safely
        return None, False, ""

    def set_session_profile(self, profile_dir: str) -> None:
        """Remembers the active profile for the current task/session."""
        self.active_session_profile = profile_dir
        logger.info(f"[BROWSER][PROFILE] Set session active profile: '{profile_dir}'")
