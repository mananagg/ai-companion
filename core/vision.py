"""Local vision model (A4) — describes an image for screen awareness.

Lazy-loaded mlx-vlm wrapper (Qwen2-VL by default). Heavy (~2GB, ~29s load),
so the model only loads on first use, then stays resident. Runs fully on
device — screen contents never leave the machine.
"""
import threading
from typing import Optional


class VisionModel:
    def __init__(self, repo: str = "mlx-community/Qwen2-VL-2B-Instruct-4bit",
                 max_tokens: int = 160):
        self.repo = repo
        self.max_tokens = max_tokens
        self._model = None
        self._proc = None
        self._cfg = None
        self._lock = threading.Lock()

    def _ensure_loaded(self):
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            from mlx_vlm import load
            from mlx_vlm.utils import load_config
            print(f"[ vision: loading {self.repo} (first use, ~2GB)… ]")
            self._model, self._proc = load(self.repo)
            self._cfg = load_config(self.repo)
            print("[ vision: ready ]")

    def describe(self, image_path: str, question: str) -> str:
        self._ensure_loaded()
        from mlx_vlm import generate
        from mlx_vlm.prompt_utils import apply_chat_template
        prompt = apply_chat_template(self._proc, self._cfg, question, num_images=1)
        out = generate(self._model, self._proc, prompt, [image_path],
                       max_tokens=self.max_tokens, verbose=False)
        text = out.text if hasattr(out, "text") else (
            out[0] if isinstance(out, tuple) else out)
        return (str(text) or "").strip()

    def locate(self, image_path: str, thing: str):
        """A7 grounding: find `thing` in the image; return (x_frac, y_frac)
        in 0..1 image fractions, or None if not found/parseable.

        Qwen2-VL grounding emits coordinates on a 0-1000 scale (either its
        native box format or JSON when asked). We ask for JSON, then parse
        ANY 2 or 4 numbers defensively — model formatting varies. Upgrade
        path per blueprint: Molmo2 (SOTA pointing) when MLX support lands."""
        import re
        raw = self.describe(
            image_path,
            f"Locate the {thing} in this image. Reply with ONLY JSON: "
            '{"bbox":[x1,y1,x2,y2]} using coordinates on a 0-1000 scale '
            "(top-left origin). No other text.")
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", raw)][:4]
        if len(nums) >= 4:
            x = (nums[0] + nums[2]) / 2.0
            y = (nums[1] + nums[3]) / 2.0
        elif len(nums) >= 2:
            x, y = nums[0], nums[1]
        else:
            return None
        if not (0 <= x <= 1000 and 0 <= y <= 1000):
            return None
        return (x / 1000.0, y / 1000.0)
