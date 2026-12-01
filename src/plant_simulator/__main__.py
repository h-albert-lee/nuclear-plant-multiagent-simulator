"""Run the seeded, no-intervention baseline and print its outcome as JSON."""
import argparse
import json
from pathlib import Path

from src.plant_simulator import PlantSimulator


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--ticks", type=int, default=500)
    args = parser.parse_args()
    if args.ticks < 1:
        parser.error("--ticks must be positive")

    scenario = Path(__file__).resolve().parents[2] / "scenarios" / "normal_baseline.yaml"
    sim = PlantSimulator(str(scenario), seed=args.seed)
    transitions = []
    for _ in range(args.ticks):
        _, changes, _ = sim.tick()
        transitions.extend({"tick": sim.state.tick, "csf": csf, "from": old, "to": new}
                           for csf, old, new in changes)
        if sim.state.safety_functions.lost_any():
            break
    print(json.dumps({"scenario": "normal_baseline", "seed": args.seed,
                      "ticks": sim.state.tick, "op_state": sim.state.op_state,
                      "safety_functions": sim.state.safety_functions.model_dump(),
                      "transitions": transitions}))


if __name__ == "__main__":
    main()
