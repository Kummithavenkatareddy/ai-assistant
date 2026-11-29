"""
Base Website Adapter Contract for sam Phase 2 Browser Automation.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional, List, Dict, Any
from contracts.action_result import ActionResult


class BaseWebsiteAdapter(ABC):
    """Abstract interface that all website-specific adapters must implement."""

    site_id: str = "generic"
    domains: List[str] = []
    aliases: List[str] = []

    def matches(self, target: str) -> bool:
        """Returns True if the target name, domain, or alias matches this adapter."""
        if not target:
            return False
        clean = target.lower().strip().replace("www.", "")
        if clean == self.site_id:
            return True
        if clean in self.aliases:
            return True
        for domain in self.domains:
            if domain in clean or clean in domain:
                return True
        return False

    @abstractmethod
    def open_site(self, **kwargs) -> ActionResult:
        """Opens the root website page."""
        pass

    @abstractmethod
    def search(self, query: str, **kwargs) -> ActionResult:
        """Executes a search on the website."""
        pass

    def navigate_section(self, section: str, **kwargs) -> ActionResult:
        """Navigates to a specific section/subpage of the website."""
        return ActionResult(
            success=False,
            action=f"{self.site_id}_navigate",
            message=f"Section navigation to '{section}' is not implemented for {self.site_id}.",
            verified=False,
            verification_status="CAPABILITY_NOT_SUPPORTED",
            error_type="CAPABILITY_NOT_SUPPORTED"
        )

    def execute_workflow(self, workflow_name: str, params: Dict[str, Any], **kwargs) -> ActionResult:
        """Executes a multi-step structured workflow (e.g. bus search)."""
        return ActionResult(
            success=False,
            action=f"{self.site_id}_{workflow_name}",
            message=f"Workflow '{workflow_name}' is not supported on {self.site_id}.",
            verified=False,
            verification_status="CAPABILITY_NOT_SUPPORTED",
            error_type="CAPABILITY_NOT_SUPPORTED"
        )

    def extract_results(self, **kwargs) -> Dict[str, Any]:
        """Extracts structured results from the current page."""
        return {}
