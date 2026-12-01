"""SDK for workflow script steps (see specs/agent-vision-script-step/SPEC.md).

A script runs as a subprocess while the workflow runtime holds the device
owner claim, so this SDK deliberately works at the RAW platform layer
(snapshot/click/swipe on the platform object) plus read-only store access.
Service-layer calls (ObservationService/ActionService) claim the device and
would deadlock against the runtime's claim — do not use them inside scripts.

Protocol: read the JSON context from stdin with load_context(); finish by
printing exactly one result object with emit_result() as the last stdout
line. Intermediate prints are ignored by the runner (kept in its tail log).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np


def load_context() -> dict:
    """Read the runner-provided JSON context from stdin."""
    return json.loads(sys.stdin.read())


def emit_result(status: str, detail: dict | None = None) -> None:
    """Print the terminal result object; must be the script's last output."""
    if status not in ("completed", "needs_agent", "failed"):
        raise ValueError(f"Invalid script status: {status}")
    print(json.dumps({"status": status, "detail": detail or {}}), flush=True)


class ScriptDevice:
    """Raw device + store access for one script step invocation."""

    def __init__(self, context: dict):
        self.context = context
        self.device_id = context["device"]
        self.store_dir = Path(context["store_dir"])
        self.artifacts_dir = Path(context["artifacts_dir"])
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self._platform = None
        self._store = None

    # -- plumbing ---------------------------------------------------------
    @property
    def platform(self):
        if self._platform is None:
            from vision_app.observation import _default_platform_factory
            self._platform = _default_platform_factory(self.device_id)
        return self._platform

    @property
    def store(self):
        if self._store is None:
            from vision_app.store import FrameStore
            self._store = FrameStore(self.store_dir)
        return self._store

    def remaining_seconds(self) -> float:
        return max(0.0, float(self.context["deadline"]) - time.time())

    @staticmethod
    def sleep(seconds: float) -> None:
        time.sleep(seconds)

    # -- raw device -------------------------------------------------------
    def snapshot(self) -> np.ndarray:
        image = self.platform.snapshot()
        if image is None or not isinstance(image, np.ndarray) or image.size == 0:
            raise RuntimeError("Platform snapshot returned no image")
        return image

    def click(self, x: int, y: int) -> bool:
        return bool(self.platform.click(int(x), int(y)))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 500) -> bool:
        return bool(self.platform.swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms)))

    def long_press(self, x: int, y: int, duration_ms: int = 1000) -> bool:
        return bool(self.platform.long_press(int(x), int(y), int(duration_ms)))

    def key_event(self, key) -> bool:
        return bool(self.platform.key_event(key))

    def type_text(self, text: str) -> bool:
        return bool(self.platform.type_text(text))

    # -- perception -------------------------------------------------------
    def save_png(self, image: np.ndarray, name: str) -> str:
        path = self.artifacts_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(path), image):
            raise RuntimeError(f"Cannot write PNG: {path}")
        return str(path)

    def save_unknown(self, image: np.ndarray, region, tag: str) -> str:
        """Self-healing capture: persist an unrecognized region for later
        review instead of blocking the flow."""
        x1, y1, x2, y2 = (int(v) for v in region)
        crop = image[max(0, y1):y2, max(0, x1):x2]
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return self.save_png(crop, f"unknown/{tag}_{stamp}.png")

    def _template(self, target: str) -> np.ndarray:
        from vision_app.assets import AssetRegistry
        assets = AssetRegistry(self.store_dir)
        _, data, _ = assets.snapshot(target)
        return assets.decode(data, target)

    def find_on_screen(self, target: str, threshold: float = 0.9, max_results: int = 10):
        """Template-match a named asset on a fresh raw snapshot.
        Returns [{bbox, center, score}] in device coordinates."""
        from service.core.opencv.open_cv_service import OpenCvService
        image = self.snapshot()
        matches = OpenCvService().find_all(image, self._template(target),
                                           threshold=threshold, max_results=max_results)
        return [{"bbox": list(m.bbox), "center": list(m.center), "score": m.score}
                for m in matches]

    def store_frame_image(self, frame_id: str) -> np.ndarray:
        return self.store.load_image(frame_id, device_id=self.device_id)

    def find_in_store_frame(self, frame_id: str, target: str, threshold: float = 0.9) -> dict:
        """Template-match a named asset on an existing stored frame (the
        runtime's pre-frame, for example). Read-only for the device."""
        from vision_app.assets import MatchingService
        return MatchingService(store=self.store).find(frame_id, target, find_all=True,
                                                      threshold=threshold)
