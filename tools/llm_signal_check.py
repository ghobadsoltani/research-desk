import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase1.config import Config
from phase6.analyst import SYSTEM, build_prompt, parse_thesis
from phase6.llm import LLMClient

cfg = Config.load(ROOT / "config.yaml")
signals = [json.loads(line) for line in (ROOT / "data/signals/signals.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
signal = signals[-1]
card = json.loads((ROOT / "data/strategy/strategy_card.json").read_text(encoding="utf-8"))
client = LLMClient(cfg)
result = client.generate(SYSTEM, build_prompt(signal, card))
print("ok", result.ok, "cached", result.cached, "error", result.error, "detail", result.detail)
print("raw:", (result.text or "")[:900])
parsed, code = parse_thesis(result.text)
print("parse_code", code)
print("parsed", json.dumps(parsed, ensure_ascii=False) if parsed else None)
