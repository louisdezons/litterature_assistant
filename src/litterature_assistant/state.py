"""Reading state with durable discard decisions independent of run snapshots."""
import re

from .core import PipelineError, load_json, save_json


def apply_discards(path, state):
    if state is None:
        return state
    papers = state.setdefault("papers", {})
    for decision in (path.parent / "discards").glob("*.json"):
        record = load_json(decision)
        key = decision.stem
        if papers.get(key, {}).get("status") != "discarded":
            papers[key] = record
    return state


def load_state(path, default=None):
    return apply_discards(path, load_json(path, default))


def save_state(path, state):
    # One permanent file per decision: a stale run cannot overwrite the ledger.
    # Also migrate old tombstones whenever the state is saved.
    for key, record in state["papers"].items():
        if record.get("status") != "discarded":
            continue
        if not re.fullmatch(r"[a-f0-9]{20}", key):
            raise PipelineError("Invalid discarded paper key.")
        decision = path.parent / "discards" / f"{key}.json"
        if not decision.exists():
            save_json(decision, record)
    apply_discards(path, state)
    save_json(path, state)
