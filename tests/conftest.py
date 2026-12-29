import copy
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase1.config import Config  # noqa: E402
from phase1.infra import FetchResult  # noqa: E402
from phase1.runner import create_context  # noqa: E402


@pytest.fixture
def config(tmp_path):
    base = Config.load(ROOT / "config.yaml")
    data = copy.deepcopy(base.data)
    data["storage"]["root"] = str(tmp_path / "data")
    data["telegram"]["allowed_chat_ids"] = [123]
    data["state"] = {
        "smart_money_labels": str(tmp_path / "state" / "smart_money_labels.json"),
        "catalyst_dir": str(tmp_path / "state" / "catalysts"),
        "social_sample_dir": str(tmp_path / "state" / "social_samples"),
    }
    data["agents"]["onchain"]["smart_money_labels_file"] = data["state"]["smart_money_labels"]
    data["agents"]["narrative"]["catalyst_dir"] = data["state"]["catalyst_dir"]
    data["agents"]["social"]["sample_dir"] = data["state"]["social_sample_dir"]
    # Tests never talk to a live model; tests that exercise the LLM layer enable it explicitly.
    data["llm"]["enabled"] = False
    return Config(data, ROOT)


@pytest.fixture
def ctx(config):
    return create_context(config, now=datetime(2026, 12, 19, 12, 1, tzinfo=timezone.utc))


class FakeFetcher:
    """Returns fixture payloads and records the calls without network access."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.as_of_ts = None

    def get_json(self, url, *, source, params=None, key_env=None, as_of_ts=None):
        self.calls.append((source, url, params))
        observed = as_of_ts or self.as_of_ts or "2026-12-19T12:00:00Z"
        for marker, payload in self.responses.items():
            if marker in url:
                if isinstance(payload, Exception):
                    raise payload
                if payload is None:
                    return FetchResult(source, url, error="no_data", observed_ts=observed)
                return FetchResult(
                    source, url, payload=payload, http_status=200,
                    observed_ts=observed, raw_hash="sha256:test",
                )
        return FetchResult(source, url, error="api_error", detail="no fixture", observed_ts=observed)
