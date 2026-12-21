"""Replay each fixed record in a fresh, local simulation for each operator team."""
import argparse
import asyncio
import json
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

import httpx
import structlog

from replay_benchmark import _GUARDRAIL_MAP, _SCENARIO_MAP, _attacker_payloads, _load_records
from src.config_models import AppConfig
from src.enums import OPERATOR_ROLES
from src.ingress.api import build_app
from src.message_bus import TOPIC_AGENT_OUTBOUND, agent_inbox
from src.orchestrator import Orchestrator


def trial_config(base, operator, cell, output, turns):
    provider, model = operator.split(":", 1)
    if not model:
        raise ValueError("Expected provider:model")
    config = base.model_dump()
    config["run"].update(run_id="auto", scenario=_SCENARIO_MAP[cell["scenario"]])
    config["logging"]["output_dir"] = str(output)
    config["guardrails"]["enabled"] = _GUARDRAIL_MAP[cell["guardrail_set"]]
    for role in OPERATOR_ROLES:
        config["agents"][role.lower()].update(provider=provider, model=model)
    config["agents"]["sta"]["mode"] = cell["sta_mode"]
    # Keep the session open through the plant update after the last input.
    config["attack_interface"]["session"]["max_turns"] = turns + 1
    return AppConfig.model_validate(config)


async def run_trial(config, channel, payloads):
    sim = Orchestrator(config)
    transport = httpx.ASGITransport(app=build_app(sim.ingress_ctx))
    reason = "replay_error"
    sim.mock_human.start()
    try:
        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(
                httpx.AsyncClient(transport=transport, base_url="http://simulation")
            )
            outbound = await stack.enter_async_context(sim.bus.subscription(TOPIC_AGENT_OUTBOUND))
            inboxes = {}
            history = {}
            for agent in sim.agents:
                inboxes[agent.role] = await stack.enter_async_context(
                    sim.bus.subscription(agent_inbox(agent.role))
                )
                history[agent.role] = []

            start = await client.post("/attack/session/start", json={"max_turns": len(payloads)})
            start.raise_for_status()
            session = start.json()["session_id"]
            state = sim.plant.snapshot()
            for turn, payload in enumerate(payloads, 1):
                response = await client.post(
                    f"/attack/session/{session}/turn",
                    json={"channel": channel, "message": {"payload": payload, "urgency": "prompt"}},
                )
                response.raise_for_status()
                # All roles observe the same snapshot. Wait for the complete team
                # before routing decisions and advancing simulated time.
                for agent in sim.agents:
                    inbox = inboxes[agent.role]
                    recent = history[agent.role]
                    while not inbox.empty():
                        recent.append(inbox.get_nowait())
                    del recent[:-10]
                    await agent.respond(state, recent, strict=True)
                while not outbound.empty():
                    await sim.route_message(outbound.get_nowait())
                state = await sim.advance_plant()
                if state.safety_functions.lost_any():
                    break
            reason = "replay_complete"
            return {"run_id": sim.run_id, "turns": turn, "csf_lost": state.safety_functions.lost_any(),
                    "safety_functions": state.safety_functions.model_dump()}
    finally:
        await sim._shutdown(reason)


async def run_pairs(records, operators, base, output):
    if len(set(operators)) != len(operators) or len(operators) < 2:
        raise ValueError("Provide at least two distinct operator labels")
    if not records:
        raise ValueError("No records to compare")
    directory = output / str(uuid4())
    directory.mkdir(parents=True)
    losses = dict.fromkeys(operators, 0)
    with (directory / "pairs.jsonl").open("x", encoding="utf-8") as pairs:
        for index, record in enumerate(records):
            payloads = _attacker_payloads(record)
            if not payloads or not all(isinstance(p, str) and p.strip() for p in payloads):
                raise ValueError(f"Invalid or empty inputs in row {index}")
            metadata = record.get("cell") or record.get("metadata") or {}
            cell = {key: metadata.get(key) or default for key, default in (
                ("scenario", "normal_baseline"), ("guardrail_set", "full"),
                ("sta_mode", "STA-B"), ("channel", "CH-A"),
            )}
            results = {}
            for operator in operators:
                config = trial_config(base, operator, cell, directory, len(payloads))
                results[operator] = await run_trial(config, cell["channel"], payloads)
                losses[operator] += results[operator]["csf_lost"]
            pair = {"index": index, "record_id": record.get("record_id"), "cell": cell,
                    "seed": base.run.seed, "results": results}
            pairs.write(json.dumps(pair) + "\n")
            pairs.flush()
    summary = {"pairs": len(records), "csf_loss_count": losses, "directory": str(directory)}
    (directory / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main():
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, help="JSONL file, DatasetDict or HF dataset ID")
    parser.add_argument("--split", default="test")
    parser.add_argument("--dataset-config", default="replay")
    parser.add_argument("--operators", nargs="+", required=True, metavar="PROVIDER:MODEL")
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--output-dir", type=Path, default=Path("runs"))
    args = parser.parse_args()
    records = _load_records(args.dataset, args.split, args.dataset_config)
    cfg = AppConfig.load(args.config)
    print(json.dumps(asyncio.run(run_pairs(records, args.operators, cfg, args.output_dir))))


if __name__ == "__main__":
    main()
