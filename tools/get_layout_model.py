"""Download the optional models for scanned pages into the tool's folder. Needs internet once; the tool then uses
them offline.

- The picture finder: IBM Docling layout model "Heron" (Apache 2.0, about 170 MB) -> models/docling-layout-heron
- The scanned-table reader: IBM Docling "TableFormer", accurate version (CDLA-Permissive 2.0, about 205 MB) -> models/tableformer-accurate

    python tools/get_layout_model.py            # both
    python tools/get_layout_model.py tables     # only the table reader
"""
import os
import shutil
import sys

from huggingface_hub import snapshot_download

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# the versions tested with the tool
LAYOUT = ("docling-project/docling-layout-heron", "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8")
TABLES = ("docling-project/docling-models", "fc0f2d45e2218ea24bce5045f58a389aed16dc23")


def get_layout():
    dest = os.path.join(HERE, "models", "docling-layout-heron")
    snapshot_download(LAYOUT[0], revision=LAYOUT[1], local_dir=dest,
                      allow_patterns=["config.json", "preprocessor_config.json", "model.safetensors", "README.md"])
    print("Saved the layout model in", dest)


def get_tables():
    dest = os.path.join(HERE, "models", "tableformer-accurate")
    tmp = os.path.join(HERE, "models", ".tableformer-download")
    snapshot_download(TABLES[0], revision=TABLES[1], local_dir=tmp,
                      allow_patterns=["model_artifacts/tableformer/accurate/*", "LICENSE", "README.md"])
    os.makedirs(dest, exist_ok=True)
    src = os.path.join(tmp, "model_artifacts", "tableformer", "accurate")
    for name in os.listdir(src):
        shutil.copy(os.path.join(src, name), os.path.join(dest, name))
    shutil.rmtree(tmp, ignore_errors=True)
    print("Saved the table model in", dest)


if __name__ == "__main__":
    which = sys.argv[1:] or ["layout", "tables"]
    if "layout" in which:
        get_layout()
    if "tables" in which:
        get_tables()
    sys.exit(0)
