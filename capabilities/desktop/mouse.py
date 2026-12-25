"""
Canonical Mouse Controller module for Sam V2.
Migrated to execution/drivers/desktop/mouse.py during Phase E6.
Generates human-like mouse movements using Bezier curve interpolation, acceleration, and micro-movements.
No cursor teleportation allowed.
"""

import time
import random
import math
from typing import List, Tuple
import logging
import pyautogui

logger = logging.getLogger(__name__)


def calculate_bezier_points(start: Tuple[int, int], end: Tuple[int, int], steps: int = 15) -> List[Tuple[int, int]]:
    """Calculates coordinates along a cubic Bezier curve with randomized control parameters."""
    x1, y1 = start
    x2, y2 = end

    # Randomize intermediate control points
    dist = math.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2)
    offset_scale = min(100.0, dist * 0.2)

    ctrl_x1 = x1 + (x2 - x1) * 0.25 + random.uniform(-offset_scale, offset_scale)
    ctrl_y1 = y1 + (y2 - y1) * 0.25 + random.uniform(-offset_scale, offset_scale)
    ctrl_x2 = x1 + (x2 - x1) * 0.75 + random.uniform(-offset_scale, offset_scale)
    ctrl_y2 = y1 + (y2 - y1) * 0.75 + random.uniform(-offset_scale, offset_scale)

    points = []
    for i in range(steps + 1):
        t = i / steps
        # Cubic Bezier formula
        x = (1 - t) ** 3 * x1 + 3 * (1 - t) ** 2 * t * ctrl_x1 + 3 * (1 - t) * t ** 2 * ctrl_x2 + t ** 3 * x2
        y = (1 - t) ** 3 * y1 + 3 * (1 - t) ** 2 * t * ctrl_y1 + 3 * (1 - t) * t ** 2 * ctrl_y2 + t ** 3 * y2
        points.append((int(x), int(y)))
    return points


class MouseController:
    """Human-like mouse movement and button click operations."""

    def __init__(self, speed_multiplier: float = 1.0):
        self.speed_multiplier = speed_multiplier

    def move_to(self, x: int, y: int) -> None:
        """Moves cursor to (x, y) along a natural Bezier curve."""
        try:
            start_x, start_y = pyautogui.position()
        except Exception:
            start_x, start_y = 0, 0

        if start_x == x and start_y == y:
            return

        dist = math.sqrt((x - start_x) ** 2 + (y - start_y) ** 2)
        # Scale steps dynamically (simulate Fitts's law)
        steps = max(8, int(dist / 25))
        points = calculate_bezier_points((start_x, start_y), (x, y), steps)

        for px, py in points:
            # Add small random micro-deviations (tremor simulation)
            mx = px + random.randint(-1, 1)
            my = py + random.randint(-1, 1)
            try:
                from execution.native_input import dispatch_mouse_move
                dispatch_mouse_move(mx, my)
            except Exception:
                pass
            time.sleep(random.uniform(0.005, 0.015) / self.speed_multiplier)

        # Snap precisely to final destination
        try:
            from execution.native_input import dispatch_mouse_move
            dispatch_mouse_move(x, y)
        except Exception:
            pass
        time.sleep(random.uniform(0.05, 0.1))

    def click(self, x: int, y: int, button: str = "left") -> None:
        """Moves to coordinates and performs a click."""
        self.move_to(x, y)
        try:
            from execution.native_input import dispatch_mouse_click
            dispatch_mouse_click(button=button)
        except Exception as e:
            logger.warning(f"[MouseController] click failed: {e}")
        time.sleep(random.uniform(0.08, 0.15))

    def double_click(self, x: int, y: int) -> None:
        """Moves to coordinates and performs a double-click."""
        self.move_to(x, y)
        try:
            from execution.native_input import dispatch_mouse_click
            dispatch_mouse_click(clicks=2)
        except Exception as e:
            logger.warning(f"[MouseController] doubleClick failed: {e}")
        time.sleep(random.uniform(0.1, 0.2))

    def right_click(self, x: int, y: int) -> None:
        """Moves to coordinates and performs a right-click."""
        self.click(x, y, button="right")

    def middle_click(self, x: int, y: int) -> None:
        """Moves to coordinates and performs a middle-click."""
        self.click(x, y, button="middle")

    def drag_to(self, start_x: int, start_y: int, end_x: int, end_y: int) -> None:
        """Drags mouse from start coordinates to end coordinates."""
        self.move_to(start_x, start_y)
        try:
            from execution.native_input import dispatch_mouse_down
            dispatch_mouse_down()
        except Exception:
            pass
        time.sleep(random.uniform(0.1, 0.2))
        self.move_to(end_x, end_y)
        try:
            from execution.native_input import dispatch_mouse_up
            dispatch_mouse_up()
        except Exception:
            pass
        time.sleep(random.uniform(0.08, 0.15))

    def scroll(self, amount: int) -> None:
        """Scrolls mouse wheel. Positive scrolls up, negative scrolls down."""
        try:
            from execution.native_input import dispatch_mouse_scroll
            dispatch_mouse_scroll(amount)
        except Exception as e:
            logger.warning(f"[MouseController] scroll failed: {e}")
        time.sleep(random.uniform(0.08, 0.15))

    def hover(self, x: int, y: int, duration_sec: float = 1.0) -> None:
        """Moves mouse and hovers over target for a specified duration."""
        self.move_to(x, y)
        time.sleep(duration_sec)


__all__ = ["MouseController", "calculate_bezier_points"]
