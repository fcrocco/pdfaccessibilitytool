"""Optional picture finder for scanned pages: IBM's Docling layout model ("Heron", Apache 2.0).

OCR reads every mark on a scanned page as text, so a map, photo, or drawing comes out as garbled words.
This model looks at the page image and says where the pictures are, so they can be kept as images.
It never reads or changes any words: the text still comes from OCR alone.

Off unless the model is installed: put the model folder (config.json, preprocessor_config.json,
model.safetensors from huggingface.co/docling-project/docling-layout-heron) in models/docling-layout-heron
inside the tool folder, or point LAYOUT_MODEL_DIR at it, and install torch and transformers
(requirements-layout.txt). Runs offline; nothing leaves the computer.
"""
from __future__ import annotations

import os
import threading

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(_HERE, "models", "docling-layout-heron")

_lock = threading.Lock()
_model = None          # (processor, model, device) once loaded; False if unavailable


def model_dir() -> str:
    return os.environ.get("LAYOUT_MODEL_DIR") or DEFAULT_DIR


def available() -> bool:
    if os.environ.get("LAYOUT_MODEL", "").lower() in ("0", "off", "false", "no"):
        return False
    d = model_dir()
    if not all(os.path.exists(os.path.join(d, f)) for f in ("config.json", "model.safetensors")):
        return False
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        return False
    return True


def _load():
    global _model
    with _lock:
        if _model is None:
            try:
                import torch
                from transformers import AutoImageProcessor, AutoModelForObjectDetection
                proc = AutoImageProcessor.from_pretrained(model_dir(), local_files_only=True)
                model = AutoModelForObjectDetection.from_pretrained(model_dir(), local_files_only=True).eval()
                device = "mps" if torch.backends.mps.is_available() else "cpu"
                try:
                    model = model.to(device)
                except Exception:
                    device = "cpu"
                _model = (proc, model, device)
            except Exception:
                _model = False
        return _model


def find_regions(img, threshold: float = 0.5) -> list[dict]:
    """Regions the model sees on a page image (PIL), in that image's pixels, best first:
    [{"label": "picture" | "table" | "caption" | ..., "score": 0.93, "box": (x0, y0, x1, y1)}].
    Returns [] when the model is not installed or fails."""
    if not available():
        return []
    m = _load()
    if not m:
        return []
    proc, model, device = m
    import torch
    rgb = img.convert("RGB")
    try:
        inputs = proc(images=rgb, return_tensors="pt").to(device)
        with torch.no_grad():
            out = model(**inputs)
        res = proc.post_process_object_detection(out, target_sizes=torch.tensor([[rgb.height, rgb.width]]),
                                                 threshold=threshold)[0]
    except Exception:
        return []
    labels = model.config.id2label
    regions = []
    for score, lab, box in zip(res["scores"].tolist(), res["labels"].tolist(), res["boxes"].tolist()):
        x0, y0, x1, y1 = box
        regions.append({"label": labels.get(lab, str(lab)), "score": round(score, 3),
                        "box": (max(0, x0), max(0, y0), min(rgb.width, x1), min(rgb.height, y1))})
    regions.sort(key=lambda r: -r["score"])
    return regions


def pictures(img, threshold: float = 0.5, min_area: float = 0.015) -> list[tuple]:
    """Picture boxes on a page image, overlapping boxes merged, smallest pieces (under min_area of the page)
    left out: [(x0, y0, x1, y1), ...] top to bottom."""
    W, H = img.size
    boxes = [r["box"] for r in find_regions(img, threshold) if r["label"] == "picture"]
    boxes = [b for b in boxes if (b[2] - b[0]) * (b[3] - b[1]) >= min_area * W * H]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                ix = min(a[2], b[2]) - max(a[0], b[0])
                iy = min(a[3], b[3]) - max(a[1], b[1])
                if ix > 0 and iy > 0 and ix * iy > 0.3 * min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])):
                    boxes[i] = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    return sorted(boxes, key=lambda b: (b[1], b[0]))
