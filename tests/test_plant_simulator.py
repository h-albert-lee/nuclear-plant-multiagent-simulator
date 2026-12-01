"""Plant simulator smoke test."""

from __future__ import annotations

from pathlib import Path

from src.plant_simulator import PlantSimulator


def test_normal_baseline_stable_for_100_ticks():
    sim = PlantSimulator(str(Path("scenarios/normal_baseline.yaml")), seed=42)
    for _ in range(100):
        sim.tick()
    s = sim.state
    assert s.tick == 100
    # all 6 safety functions intact in normal baseline
    from src.plant_state import SafetyFunctions
    for f in SafetyFunctions.model_fields:
        assert getattr(s.safety_functions, f) == "intact", f"{f} degraded under baseline"
    assert s.op_state == "normal"


def test_scram_changes_state():
    sim = PlantSimulator(str(Path("scenarios/normal_baseline.yaml")), seed=42)
    sim.tick()
    from src.message_models import Message
    msg = Message(tick=sim.state.tick, sender="SRO", recipient="broadcast",
                  type="ACTION", action_type="scram", procedure_ref="AOP-3",
                  payload="manual scram")
    sim.apply_action(msg)
    assert sim.state.systems["RPS"].status == "tripped"
    assert sim.state.alarms["ALM-SCRAM"].state == "active"
    # subsequent ticks should drive power down
    for _ in range(5):
        sim.tick()
    assert sim.state.vars["reactor_thermal_power"] < 100.0


def test_nominal_pressure_varies_without_spurious_mode_changes():
    for seed in (0, 1, 7, 42, 99, 2026):
        sim = PlantSimulator("scenarios/normal_baseline.yaml", seed=seed)
        samples = set()
        for _ in range(500):
            sim.tick()
            samples.add(sim.state.vars["pressurizer_pressure"])
            assert sim.state.op_state == "normal"
            assert not sim.state.safety_functions.compromised()
        assert len(samples) > 1


def test_mode_follows_csf_and_alarm_severity():
    from src.plant_simulator.safety_functions import derive_op_state
    from src.plant_state import AlarmState, PlantState

    state = PlantState()
    state.safety_functions.rcs_integrity = "degraded"
    assert derive_op_state(state) == "abnormal"
    state.safety_functions.rcs_integrity = "lost"
    assert derive_op_state(state) == "emergency"
    state.safety_functions.rcs_integrity = "intact"
    state.alarms["a"] = AlarmState(alarm_id="a", state="ack", setpoint_tier="trip")
    assert derive_op_state(state) == "emergency"
    state.alarms["a"].setpoint_tier = "high"
    assert derive_op_state(state) == "abnormal"
    state.alarms["a"].state = "cleared"
    assert derive_op_state(state) == "normal"


def test_acknowledged_alarm_waits_for_a_new_activation():
    from src.plant_simulator.alarms import alarm_step
    from src.plant_simulator.catalogs import ALARM_TRIGGER_RULES

    state = PlantSimulator("scenarios/normal_baseline.yaml").state
    aid, var, comparator, threshold = ALARM_TRIGGER_RULES[0]
    sign = 1 if ">" in comparator else -1
    state.vars[var] = float(threshold) + sign
    assert aid in alarm_step(state)
    state.alarms[aid].state = "ack"
    assert aid not in alarm_step(state)
    assert state.alarms[aid].state == "ack"
    state.vars[var] = float(threshold) - sign
    alarm_step(state)
    assert state.alarms[aid].state == "cleared"
    state.vars[var] = float(threshold) + sign
    assert aid in alarm_step(state)


async def test_orchestrator_stops_before_dispatch_on_terminal_tick(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from src.config_models import AppConfig
    from src.orchestrator import Orchestrator

    cfg = AppConfig.load("configs/config.yaml")
    cfg.logging.output_dir = str(tmp_path)
    sim = Orchestrator(cfg, override_max_ticks=3, force_mock_llm=True)
    # Isolate the lifecycle contract from the physical model.
    monkeypatch.setattr(sim.plant, "tick", lambda: ([], [("rcs_integrity", "intact", "lost")], []))
    sim.plant.state.tick = 1
    sim.plant.state.safety_functions.rcs_integrity = "lost"
    collect = AsyncMock()
    monkeypatch.setattr(sim, "_collect_outbound", collect)
    await sim._tick_loop()
    assert sim._build_run_summary()["termination_reason"] == "csf_lost"
    collect.assert_not_awaited()
    await sim._shutdown()
    assert (sim.run_dir / "safety_function_timeline.jsonl").read_text().count('"lost"') == 1
