import json
import time
from datetime import datetime
from typing import Optional, Dict, Any, Tuple
from PIL import Image
from logs.logger import logger
from services.screen_capture_service import ScreenCaptureService
from services.vision_providers import (
    VisionProvider,
    GeminiVisionProvider,
    OpenAIVisionProvider,
    LocalVisionProvider,
    get_prompt_for_intent
)
from ws.events import emit_chain_event
from memory.memory_manager import get_memory

# Global/in-memory reference for the latest vision analysis
_latest_analysis: Optional[Dict[str, Any]] = None
_latest_screenshot: Optional[Image.Image] = None
_latest_metadata: Optional[Dict[str, Any]] = None
_latest_timestamp: Optional[str] = None

class VisionManager:
    """Orchestrates screen capture, vision models routing, memory caching, and event emitting."""

    def __init__(self, provider_name: str = "gemini"):
        self.providers: Dict[str, VisionProvider] = {
            "gemini": GeminiVisionProvider(),
            "openai": OpenAIVisionProvider(),
            "local": LocalVisionProvider()
        }
        self.active_provider_name = provider_name
        
    @property
    def active_provider(self) -> VisionProvider:
        """Gets the currently selected VisionProvider."""
        return self.providers.get(self.active_provider_name, self.providers["gemini"])

    def set_provider(self, provider_name: str) -> None:
        """Dynamically switches the active vision provider."""
        name = provider_name.lower().strip()
        if name in self.providers:
            self.active_provider_name = name
            logger.info(f"[VisionManager] Switched active provider to '{name}'")
        else:
            logger.warning(f"[VisionManager] Provider '{name}' is not supported. Keeping '{self.active_provider_name}'")

    @classmethod
    def get_latest_analysis(cls) -> Optional[Dict[str, Any]]:
        """Returns the in-memory cache of the most recent screen analysis dict."""
        global _latest_analysis
        return _latest_analysis

    @classmethod
    def get_latest_screenshot(cls) -> Optional[Image.Image]:
        """Returns the cached PIL Image of the last screenshot taken."""
        global _latest_screenshot
        return _latest_screenshot

    @classmethod
    def get_latest_metadata(cls) -> Optional[Dict[str, Any]]:
        """Returns the cached metadata dictionary of the last screen capture."""
        global _latest_metadata
        return _latest_metadata

    @classmethod
    def get_screen_context(cls) -> Optional[Dict[str, Any]]:
        """Returns a structured screen context dict for conversation injection."""
        global _latest_analysis, _latest_timestamp
        if not _latest_analysis:
            return None
        return {
            "application": _latest_analysis.get("application", "unknown"),
            "screen_type": _latest_analysis.get("screen_type", "unknown"),
            "summary": ", ".join(_latest_analysis.get("important_text", [])[:3]) or "No summary available",
            "errors": _latest_analysis.get("errors", []),
            "timestamp": _latest_timestamp or "unknown",
        }

    @classmethod
    def clear_memory(cls) -> None:
        """Clears all cached in-memory vision variables."""
        global _latest_analysis, _latest_screenshot, _latest_metadata, _latest_timestamp
        _latest_analysis = None
        _latest_screenshot = None
        _latest_metadata = None
        _latest_timestamp = None
        logger.info("[VisionManager] Vision Memory cache cleared.")

    def capture_and_analyze(
        self, 
        question: str, 
        capture_type: str = "primary", 
        bbox: Optional[Tuple[int, int, int, int]] = None,
        intent_type: str = "screen_analyze"
    ) -> Dict[str, Any]:
        """
        Runs the full Neural Vision perception pipeline:
        Screen Capture -> Event Emit -> Compression -> Model Analysis -> Parse Output -> Save to DB -> Completed Emit.
        
        Args:
            question: The user's question about the screen.
            capture_type: Type of screen capture (primary, active, all, region).
            bbox: Bounding box for region capture.
            intent_type: The vision intent type for tailored prompts
                         (describe_screen, screen_summary, screen_error_analysis, screen_analyze).
        """
        global _latest_analysis, _latest_screenshot, _latest_metadata, _latest_timestamp
        
        # 1. Screen Capture Execution
        capture_start = time.time()
        
        if capture_type == "active":
            capture_payload = ScreenCaptureService.capture_active_window()
        elif capture_type == "all":
            capture_payload = ScreenCaptureService.capture_all_monitors()
        elif capture_type == "region" and bbox:
            capture_payload = ScreenCaptureService.capture_region(bbox)
        else:
            capture_payload = ScreenCaptureService.capture_primary_monitor()
            
        capture_duration = time.time() - capture_start
        
        image = capture_payload["image"]
        image_b64 = capture_payload["image_b64"]
        metadata = capture_payload["metadata"]
        
        _latest_screenshot = image
        _latest_metadata = metadata
        
        # Emit SCREEN_CAPTURED event
        emit_chain_event("SCREEN_CAPTURED", {
            "image_b64": image_b64,
            "metadata": metadata
        })
        
        # Emit VISION_ANALYSIS_STARTED event
        emit_chain_event("VISION_ANALYSIS_STARTED", {
            "provider": self.active_provider_name,
            "question": question
        })
        
        # 2. Vision Model Analysis Execution
        # Build intent-aware prompt
        tailored_prompt = get_prompt_for_intent(intent_type, question)
        logger.info(f"[VisionManager] Using intent_type='{intent_type}' for prompt generation")
        
        analysis_start = time.time()
        try:
            raw_response = self.active_provider.analyze(image, tailored_prompt)
            analysis_duration = time.time() - analysis_start
        except Exception as e:
            analysis_duration = time.time() - analysis_start
            logger.error(f"[VisionManager] Active provider '{self.active_provider_name}' analysis failed: {e}")
            error_analysis = {
                "application": metadata.get("active_application", "unknown"),
                "screen_type": "unknown",
                "visible_elements": [],
                "important_text": [],
                "errors": [f"Vision analysis failed: {str(e)}"],
                "recommended_actions": ["Retry the screen analysis command."]
            }
            _latest_analysis = error_analysis
            emit_chain_event("VISION_ANALYSIS_COMPLETED", {
                "analysis": error_analysis,
                "error": str(e)
            })
            return error_analysis

        # 3. Parse and Validate Output JSON
        parsed_analysis = self._parse_and_validate_json(raw_response)
        _latest_analysis = parsed_analysis
        _latest_timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        
        # Prepare Logging Metrics
        metrics = {
            "capture_duration_sec": capture_duration,
            "analysis_duration_sec": analysis_duration,
            "token_usage": -1,  # Default if not provided
            "confidence": 0.95  # Default validation confidence
        }
        
        # 4. Save to Persistent DB (vision_history)
        timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        get_memory().log_vision_analysis(
            timestamp=timestamp,
            question=question,
            active_app=parsed_analysis["application"],
            analysis=parsed_analysis,
            provider=self.active_provider_name,
            metrics=metrics
        )
        
        # Emit VISION_ANALYSIS_COMPLETED event
        emit_chain_event("VISION_ANALYSIS_COMPLETED", {
            "analysis": parsed_analysis,
            "metrics": metrics
        })
        
        return parsed_analysis

    @staticmethod
    def _parse_and_validate_json(raw_text: str) -> Dict[str, Any]:
        """Cleans code blocks and safely decodes the vision JSON response, reinforcing fallback schemas."""
        text = raw_text.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            end_idx = len(lines) - 1
            for i in range(len(lines) - 1, 0, -1):
                if lines[i].strip() == "```":
                    end_idx = i
                    break
            text = "\n".join(lines[1:end_idx])
        text = text.strip()
        
        try:
            data = json.loads(text)
        except Exception as e:
            logger.warning(f"[VisionManager] JSONDecodeError parsing raw vision response: {e} | raw={raw_text!r}")
            # Try basic fallback extraction or structure wrapping
            data = {}
            
        validated = {
            "application": data.get("application") or "unknown",
            "screen_type": data.get("screen_type") or "unknown",
            "visible_elements": data.get("visible_elements") or [],
            "important_text": data.get("important_text") or [],
            "errors": data.get("errors") or [],
            "recommended_actions": data.get("recommended_actions") or []
        }
        
        # Normalize elements as lists
        for key in ["visible_elements", "important_text", "errors", "recommended_actions"]:
            val = validated[key]
            if not isinstance(val, list):
                if val:
                    validated[key] = [str(val)]
                else:
                    validated[key] = []
                    
        return validated
