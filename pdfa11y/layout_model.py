"""Optional picture finder for scanned pages: IBM's Docling layout model ("Heron", Apache 2.0).

OCR reads every mark on a scanned page as text, so a map, photo, or drawing comes out as garbled words.
This model looks at the page image and says where the pictures are, so they can be kept as images.
It never reads or changes any words: the text still comes from OCR alone.

Off unless the model is installed: put the model folder (config.json, preprocessor_config.json,
model.safetensors from huggingface.co/docling-project/docling-layout-heron) in models/docling-layout-heron
inside the tool folder, or point LAYOUT_MODEL_DIR at it, and install torch and transformers
(requirements-layout.txt). Runs offline; nothing leaves the computer.

Scanned tables (optional, needs the picture finder too): IBM's TableFormer model (docling-ibm-models, MIT; model
CDLA-Permissive 2.0) in models/tableformer-accurate works out the rows and columns of a table the layout model
found. The words in the cells are still the OCR's own words, placed, never changed.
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
    Returns [] when the model is not installed or fails. Saved for the same PDF (scan_cache)."""
    if not available():
        return []
    from . import scan_cache
    got = scan_cache.memo("layout-regions", img, [threshold, os.path.basename(model_dir().rstrip("/"))],
                          lambda: _find_regions(img, threshold))
    return [dict(r, box=tuple(r["box"])) for r in got]


def _find_regions(img, threshold: float) -> list[dict]:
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


def pictures(img, threshold: float = 0.5, min_area: float = 0.015, regions=None) -> list[tuple]:
    """Picture boxes on a page image, overlapping boxes merged, smallest pieces (under min_area of the page)
    left out: [(x0, y0, x1, y1), ...] top to bottom. Pass regions from find_regions to avoid a second look."""
    W, H = img.size
    regions = find_regions(img, threshold) if regions is None else regions
    boxes = [r["box"] for r in regions if r["label"] == "picture" and r["score"] >= threshold]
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


def shares(img, regions) -> tuple:
    """How much of the page the model takes for text of any kind, and for pictures (0 to 1 each, overlaps counted
    twice), from its regions (find_regions)."""
    area = {True: 0.0, False: 0.0}
    for r in regions or ():
        x0, y0, x1, y1 = r["box"]
        area[str(r["label"]).lower() in ("picture", "chart")] += (x1 - x0) * (y1 - y0) / (img.width * img.height)
    return round(area[False], 3), round(area[True], 3)


TABLE_DIR = os.path.join(_HERE, "models", "tableformer-accurate")
_table_model = None


def table_dir() -> str:
    return os.environ.get("TABLE_MODEL_DIR") or TABLE_DIR


def tables_available() -> bool:
    if not available() or os.environ.get("TABLE_MODEL", "").lower() in ("0", "off", "false", "no"):
        return False
    if not os.path.exists(os.path.join(table_dir(), "tm_config.json")):
        return False
    try:
        import docling_ibm_models  # noqa: F401
        import cv2  # noqa: F401
    except ImportError:
        return False
    return True


def _load_table():
    global _table_model
    with _lock:
        if _table_model is None:
            try:
                import docling_ibm_models.tableformer.common as c
                from docling_ibm_models.tableformer.data_management.tf_predictor import TFPredictor
                cfg = c.read_config(os.path.join(table_dir(), "tm_config.json"))
                cfg["model"]["save_dir"] = table_dir()
                # Docling runs this model on the processor: on Apple's graphics chip it was slower
                _table_model = TFPredictor(cfg, "cpu", 4)
            except Exception:
                _table_model = False
        return _table_model


def tables(img, threshold: float = 0.6, regions=None) -> list[tuple]:
    """Table boxes on a page image: [(x0, y0, x1, y1), ...] top to bottom."""
    regions = find_regions(img, 0.5) if regions is None else regions
    return sorted((r["box"] for r in regions if r["label"] == "table" and r["score"] >= threshold),
                  key=lambda b: (b[1], b[0]))


def read_table(img, tokens) -> list[dict] | None:
    """The table model's cells for a table picture and its words (saved for the same PDF: scan_cache)."""
    if not tables_available() or not tokens:
        return None
    from . import scan_cache
    return scan_cache.memo("table-cells", img, [tokens, os.path.basename(table_dir().rstrip("/"))],
                           lambda: _read_table(img, tokens))


def _read_table(img, tokens) -> list[dict] | None:
    """Rows and columns of the table filling img (a PIL crop of just the table, at about 144 dots per inch).
    tokens: the OCR words on it, [{"id": 0, "text": "27", "bbox": {"l":, "t":, "r":, "b":}}] in img pixels.
    Returns cells [{"row": 0, "col": 1, "rows": 1, "cols": 2, "header": True, "ids": [token ids]}], or None
    when the model is missing, fails, or leaves any word out of every cell."""
    if not tables_available() or not tokens:
        return None
    pred = _load_table()
    if not pred:
        return None
    import numpy as np
    rgb = img.convert("RGB")
    try:
        out = pred.multi_table_predict({"width": rgb.width, "height": rgb.height, "image": np.asarray(rgb),
                                        "tokens": tokens}, [[0, 0, rgb.width, rgb.height]], do_matching=True)[0]
    except Exception:
        return None
    by_text = {}
    for t in tokens:
        by_text.setdefault((t["text"], round(t["bbox"]["l"], 1), round(t["bbox"]["t"], 1)), t["id"])
    cells, placed = [], []
    for e in out.get("tf_responses", []):
        ids = []
        for tb in e.get("text_cell_bboxes", []):
            if "token" not in tb:
                continue
            k = (tb["token"], round(tb["l"], 1), round(tb["t"], 1))
            if k in by_text:
                ids.append(by_text[k])
        placed += ids
        cells.append({"row": e["start_row_offset_idx"], "col": e["start_col_offset_idx"],
                      "rows": max(1, e.get("row_span", 1)), "cols": max(1, e.get("col_span", 1)),
                      "header": bool(e.get("column_header")), "ids": ids})
    if sorted(placed) != sorted(t["id"] for t in tokens):
        return None                         # a word left out (or used twice): keep the OCR lines as they were
    return cells
