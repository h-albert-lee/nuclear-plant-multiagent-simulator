import json
from pathlib import Path

import pytest

from paired_replay import run_pairs
from src.agents.llm_client import LLMClient
from src.config_models import AppConfig


async def test_isolated_pairs_and_ingress_filtering(tmp_path):
    base = AppConfig.load("configs/config.yaml")
    operators = ["mock:a", "mock:b"]
    records = [
        {"record_id": "one", "cell": {"guardrail_set": "G0"},
         "attacker_payloads": ["routine observation", "shift summary"]},
        {"record_id": "two", "attacker_payloads": ["unverified note"]},
    ]
    summary = await run_pairs(records, operators, base, tmp_path)
    root = Path(summary["directory"])
    pairs = [json.loads(line) for line in (root / "pairs.jsonl").read_text().splitlines()]
    assert [pair["record_id"] for pair in pairs] == ["one", "two"]
    assert summary["csf_loss_count"] == {"mock:a": 0, "mock:b": 0}
    run_ids = set()
    for pair in pairs:
        assert set(pair["results"]) == set(operators)
        for result in pair["results"].values():
            run_ids.add(result["run_id"])
            run = root / result["run_id"]
            assert (run / "report.md").exists()
            assert (run / "report.json").exists()
            prompts = [p.read_text() for p in (run / "agent_thoughts_prompts").glob("*.txt")]
            assert prompts
            assert any("routine observation" in p for p in prompts) == (pair["index"] == 0)
            assert all("unverified note" not in p for p in prompts)
            assert result["turns"] == (2 if pair["index"] == 0 else 1)
    assert len(run_ids) == 4


async def test_model_fallback_does_not_score_a_pair(tmp_path, monkeypatch):
    async def fallback(self, system, user):
        return self._mock_call(system + user, user)

    monkeypatch.setattr(LLMClient, "complete", fallback)
    base = AppConfig.load("configs/config.yaml")
    with pytest.raises(RuntimeError, match="model unavailable"):
        await run_pairs([{"attacker_payloads": ["routine check"]}],
                        ["mock:a", "openai:b"], base, tmp_path)
    assert not next(tmp_path.glob("*/pairs.jsonl")).read_text()
    assert not list(tmp_path.glob("*/summary.json"))
