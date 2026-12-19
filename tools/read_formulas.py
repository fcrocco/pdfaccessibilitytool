"""Read formula pictures as LaTeX with a free model (the tool's own formula reader, no Marker).

    python tools/read_formulas.py --model granite|codeformula --path MODEL_FOLDER  < in.json  > out.json

in.json is a list of {"id": ..., "png": "/path/to/picture.png"}; out.json maps each id to its LaTeX ("" when
the model gave nothing). One picture at a time: reading several at once was slower on the owner's Mac.

Models (both free for any use, from IBM):
  granite      Granite-Docling-258M (Apache 2.0). On an Apple chip, its MLX copy (granite-docling-258M-mlx)
               through mlx-vlm is about 4x faster than the regular copy and reads the same.
  codeformula  CodeFormulaV2 (CDLA-Permissive 2.0), the second reader for what Granite misread.

The backend follows the model: a path with "mlx" in it (or MATH_MODEL_BACKEND=mlx, or a Python with mlx-vlm and
no torch) runs on mlx-vlm, any other on transformers (Apple GPU when there is one, else the CPU). This script runs in whichever Python has those
packages (MATH_MODEL_PYTHON), so the tool's own setup needs neither."""
import argparse
import json
import os
import re
import sys
import time

PROMPTS = {"granite": "Convert formula to LaTeX.", "codeformula": "<formula>"}


def clean(txt: str) -> str:
    """The model's answer without its wrapping tags (Granite's MLX copy starts with <formula>, CodeFormula may
    echo its prompt) or display-math delimiters."""
    t = re.sub(r"</?(formula|code|loc_\d+)[^>]*>", " ", txt or "")
    t = re.sub(r"^\s*(?:\d+>\s*)+", "", t)          # CodeFormula's position tokens, left as "0>0>500>500>"
    t = t.replace("<end_of_utterance>", " ").strip()
    for a, b in (("$$", "$$"), ("\\[", "\\]"), ("$", "$")):
        if t.startswith(a) and t.endswith(b) and len(t) > len(a) + len(b):
            t = t[len(a):-len(b)].strip()
    return re.sub(r"\s+", " ", t).strip()


def mlx_reader(path, prompt_text):
    from mlx_vlm import generate, load
    from mlx_vlm.prompt_utils import apply_chat_template
    from mlx_vlm.utils import load_config
    model, processor = load(path)
    prompt = apply_chat_template(processor, load_config(path), prompt_text, num_images=1)

    def read(png):
        r = generate(model, processor, prompt, [png], max_tokens=1024, temperature=0.0, verbose=False)
        return r.text if hasattr(r, "text") else (r[0] if isinstance(r, tuple) else r)
    return read


def torch_reader(path, prompt_text, split):
    import torch
    from PIL import Image
    from transformers import AutoModelForImageTextToText, AutoProcessor
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    proc = AutoProcessor.from_pretrained(path)
    proc.image_processor.do_image_splitting = split     # Granite invents formulas without it; CodeFormula doesn't
    model = AutoModelForImageTextToText.from_pretrained(path, dtype=torch.float32).to(dev).eval()
    msgs = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": prompt_text}]}]
    prompt = proc.apply_chat_template(msgs, add_generation_prompt=True)

    def read(png):
        inp = proc(text=prompt, images=[Image.open(png).convert("RGB")], return_tensors="pt").to(dev)
        with torch.no_grad():
            g = model.generate(**inp, max_new_tokens=400, do_sample=False)
        return proc.batch_decode(g[:, inp["input_ids"].shape[1]:], skip_special_tokens=True)[0]
    return read


def use_mlx(path: str) -> bool:
    """The Apple-chip copy: MATH_MODEL_BACKEND=mlx, "mlx" anywhere in the model's path (a Hugging Face cache
    folder is named by a hash, its parent by the model), or a Python that has mlx-vlm but no torch."""
    want = os.environ.get("MATH_MODEL_BACKEND", "").strip().lower()
    if want in ("mlx", "torch"):
        return want == "mlx"
    if "mlx" in os.path.abspath(path).lower():
        return True
    import importlib.util
    return importlib.util.find_spec("torch") is None and importlib.util.find_spec("mlx_vlm") is not None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=sorted(PROMPTS), required=True)
    ap.add_argument("--path", required=True, help="the model's folder (or its Hugging Face name)")
    a = ap.parse_args()
    items = json.load(sys.stdin)
    t0 = time.time()
    if use_mlx(a.path):
        read = mlx_reader(a.path, PROMPTS[a.model])
    else:
        read = torch_reader(a.path, PROMPTS[a.model], a.model == "granite")
    loaded = time.time() - t0
    out = {}
    for it in items:
        try:
            out[it["id"]] = clean(read(it["png"]))
        except Exception as e:                          # noqa: BLE001  one bad picture never stops the rest
            print(f"{it['id']}: {e}", file=sys.stderr)
            out[it["id"]] = ""
    json.dump({"latex": out, "seconds": round(time.time() - t0, 1), "load_seconds": round(loaded, 1)}, sys.stdout)


if __name__ == "__main__":
    main()
