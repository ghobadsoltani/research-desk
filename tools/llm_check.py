import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase1.config import Config
from phase6.llm import LLMClient

cfg = Config.load(Path("config.yaml"))
client = LLMClient(cfg)
print("provider", client.provider, "enabled", client.enabled, "model", cfg.get("llm.model"))
res = client.generate(
    "You reply with strict JSON only.",
    'Return JSON with keys ok (true) and note (string "pipeline check").',
)
print("ok", res.ok, "provider", res.provider, "model", res.model, "cached", res.cached,
      "error", res.error, "detail", res.detail)
print("text", (res.text or "")[:300])
