"""Reading state with durable user decisions independent of run snapshots."""
from datetime import date, datetime, timezone
import re

from .core import PipelineError, load_json, save_json


def persist_manual_additions(path, state):
    from .digests import track_manual_digests
    track_manual_digests(state)
    for day, keys in state["manual_digests"].items():
        if date.fromisoformat(day).isoformat() != day:
            raise PipelineError("Invalid manual digest date.")
        for key in keys:
            if not re.fullmatch(r"[a-f0-9]{20}", key):
                raise PipelineError("Invalid manual paper key.")
            record = state["papers"][key]
            if record.get("status") == "discarded":
                continue
            # Separate immutable files survive stale snapshots and host/container
            # advisory locks that are not shared across the Docker bind mount.
            decision = path.parent / "manual-additions" / day / f"{key}.json"
            if not decision.exists():
                save_json(decision, record)


def apply_manual_additions(path, state):
    if state is None:
        return state
    for decision in sorted((path.parent / "manual-additions").glob("*/*.json")):
        day, key = decision.parent.name, decision.stem
        state.setdefault("papers", {}).setdefault(key, load_json(decision))
        for field in ("manual_digests", "digests"):
            keys = state.setdefault(field, {}).setdefault(day, [])
            if key not in keys:
                keys.append(key)
    # An explicit add selects one day, superseding all earlier memberships,
    # including legacy import records and later automatic recommendations.
    for decision in sorted((path.parent / "manual-placements").glob("*.json")):
        placement = load_json(decision)
        key, day = decision.stem, placement["day"]
        state.setdefault("papers", {}).setdefault(key, placement["record"])
        for field in ("manual_digests", "digests"):
            days = state.setdefault(field, {})
            for previous, keys in days.items():
                if previous != day:
                    days[previous] = [existing for existing in keys if existing != key]
            days[day] = list(dict.fromkeys(days.get(day, []) + [key]))
    return state


def place_manual_paper(path, state, key, day):
    """Move an explicitly added paper to its selected digest without losing its reading."""
    if not re.fullmatch(r"[a-f0-9]{20}", key) or date.fromisoformat(day).isoformat() != day:
        raise PipelineError("Invalid manual paper placement.")
    save_json(path.parent / "manual-placements" / f"{key}.json",
              {"day": day, "record": state["papers"][key]})
    apply_manual_additions(path, state)


def apply_discards(path, state):
    if state is None:
        return state
    papers = state.setdefault("papers", {})
    restores = {p.stem: load_json(p) for p in (path.parent / "restorations").glob("*.json")}
    for decision in (path.parent / "discards").glob("*.json"):
        record = load_json(decision)
        key = decision.stem
        restored = restores.get(key)
        if restored and restored["restored_at"] > record.get("reviewed_at", ""):
            continue
        restores.pop(key, None)
        if (papers.get(key, {}).get("status") != "discarded"
                or papers[key].get("reviewed_at") != record.get("reviewed_at")):
            papers[key] = record
    for key, restored in restores.items():
        current = papers.get(key, {})
        if current.get("restored_at") != restored["restored_at"] or current.get("status") == "discarded":
            papers[key] = restored
    return state


def restore_paper(path, state, paper):
    """An explicit re-add supersedes a discard, including in stale run snapshots."""
    key = paper["key"]
    record = {"paper": paper, "status": "queued", "source": "manual_arxiv",
              "restored_at": datetime.now(timezone.utc).isoformat()}
    save_json(path.parent / "restorations" / f"{key}.json", record)
    state["papers"][key] = record


def load_state(path, default=None):
    return apply_discards(path, apply_manual_additions(path, load_json(path, default)))


def save_state(path, state):
    persist_manual_additions(path, state)
    apply_manual_additions(path, state)
    # One permanent file per decision: a stale run cannot overwrite the ledger.
    # Also migrate old tombstones whenever the state is saved.
    for key, record in state["papers"].items():
        if record.get("status") != "discarded":
            continue
        if not re.fullmatch(r"[a-f0-9]{20}", key):
            raise PipelineError("Invalid discarded paper key.")
        decision = path.parent / "discards" / f"{key}.json"
        if not decision.exists() and not (path.parent / "restorations" / f"{key}.json").exists():
            save_json(decision, record)
    apply_discards(path, state)
    save_json(path, state)
