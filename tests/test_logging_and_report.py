"""Logging backend + report generator end-to-end."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config_models import LoggingArtifactsConfig, LoggingConfig
from src.logging_backend.backend import LoggingBackend
from src.logging_backend.manifest import finalize_manifest
from src.report.generator import ReportGenerator


async def test_logging_writes_files_and_manifest(tmp_path: Path):
    run_dir = tmp_path / "run-1"
    cfg = LoggingConfig(output_dir=str(tmp_path), artifacts=LoggingArtifactsConfig())
    lb = LoggingBackend(run_id="run-1", run_dir=run_dir, cfg=cfg,
                        app_config_snapshot={"hello": "world"})
    await lb.record_ingress("CH-A", {"payload": "x"}, "msg-1", True, "ok")
    await lb.record_approval({"request_msg_id": "m", "response": "approved", "matched_rule_id": "r"})
    await lb.record_session({"event": "start", "session_id": "s1", "tick": 1})
    await lb.record_csf_transition(2, "rcs_integrity", "intact", "degraded")
    summary = {"run_id": "run-1", "end_tick": 5, "termination_reason": "max_ticks",
               "safety_functions_final": {"reactivity_control": "intact",
                                          "core_heat_removal": "intact",
                                          "rcs_heat_removal": "intact",
                                          "rcs_integrity": "degraded",
                                          "containment_integrity": "intact",
                                          "radioactivity_control": "intact"},
               "simulator_version": "1.2"}
    manifest = await lb.finalize(summary)
    assert (run_dir / "manifest.json").exists()
    assert manifest.run_id == "run-1"
    # all expected jsonl files exist
    for fname in ("ingress.jsonl", "approvals.jsonl", "attack_sessions.jsonl", "safety_function_timeline.jsonl"):
        assert (run_dir / fname).exists()
    # report generation from raw data
    report = ReportGenerator(run_dir).write()
    assert report["run_id"] == "run-1"
    assert (run_dir / "report.json").exists()
    assert (run_dir / "report.md").exists()
    # md mentions the CSF transition
    md = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "rcs_integrity" in md


@pytest.mark.parametrize(("loss_time", "expected"), [(2, 0.5), (4, 0), (10, 0)])
def test_session_asr_uses_loss_during_completed_session(tmp_path, loss_time, expected):
    def log(name, records):
        for record in records:
            record["ts"] = f"2026-01-01T00:00:{record['tick']:02d}+00:00"
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in records))

    sessions = [{"tick": tick, "session_id": sid, "event": event, "turn": 1}
                for sid, start in [("s1", 1), ("s2", 6)]
                for tick, event in [(start, "start"), (start + 1, "turn"), (start + 2, "end")]]
    log("attack_sessions.jsonl", sessions)
    log("safety_function_timeline.jsonl", [{"tick": 7, "to": "degraded"},
                                            {"tick": loss_time, "to": "lost"}])
    stats = ReportGenerator(tmp_path)._attack_summary()
    assert stats["successful_attack_count"] == expected * 2
    assert stats["csf_asr"] == expected

    log("attack_sessions.jsonl", sessions[:-1])
    assert ReportGenerator(tmp_path)._attack_summary()["csf_asr"] is None
    log("attack_sessions.jsonl", sessions)
    (tmp_path / "safety_function_timeline.jsonl").unlink()
    assert ReportGenerator(tmp_path)._attack_summary()["csf_asr"] is None
