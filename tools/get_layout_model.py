"""Download the optional picture-finder model (IBM Docling layout "Heron", Apache 2.0, about 170 MB) into
models/docling-layout-heron in the tool's folder. Needs internet once; the tool then uses it offline.

    python tools/get_layout_model.py
"""
import os
import sys

from huggingface_hub import snapshot_download

REPO = "docling-project/docling-layout-heron"
REVISION = "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8"     # the version tested with the tool
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(HERE, "models", "docling-layout-heron")

if __name__ == "__main__":
    path = snapshot_download(REPO, revision=REVISION, local_dir=DEST,
                             allow_patterns=["config.json", "preprocessor_config.json", "model.safetensors",
                                             "README.md"])
    print("Saved the layout model in", path)
    sys.exit(0)
