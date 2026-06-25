from logs.logger import logger

class LifecycleManager:
    """Manages the active lifecycle session state of the Buddy AI Assistant."""

    def __init__(self) -> None:
        self.is_active = False
        logger.info("[LifecycleManager] Initialized in INACTIVE state.")

    def start(self) -> None:
        """Sets the lifecycle state to active."""
        self.is_active = True
        logger.info("[LifecycleManager] Assistant lifecycle started. State: ACTIVE.")

    def stop(self) -> None:
        """Sets the lifecycle state to inactive."""
        self.is_active = False
        logger.info("[LifecycleManager] Assistant lifecycle stopped. State: INACTIVE.")
