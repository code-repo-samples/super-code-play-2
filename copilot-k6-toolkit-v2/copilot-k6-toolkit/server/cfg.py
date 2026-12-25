import json
from pathlib import Path
CFG = json.load(open(Path(__file__).parent / "config/standard.json", encoding="utf-8-sig"))
