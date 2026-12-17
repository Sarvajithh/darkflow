import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
CONFIG = json.loads((DATA / "config.json").read_text())
SKUS = {s["sku_id"]: s for s in json.loads((DATA / "skus.json").read_text())}
STORES = json.loads((DATA / "stores.json").read_text())
