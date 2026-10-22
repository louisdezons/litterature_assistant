"""Digest membership, separate from the shared cache of paper readings."""
from datetime import date, datetime

from .state import save_state
from .core import save_json


def is_collection_day(day):
    return date.fromisoformat(day).weekday() < 5


def backup_directory(cfg):
    return cfg["data_dir"] / "digest-backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def manual_keys(state, day):
    if "manual_digests" in state:
        return state["manual_digests"].get(day, [])
    # Older manual imports only recorded provenance on the paper itself.
    return [key for key in state["digests"].get(day, [])
            if state["papers"][key].get("source") == "manual_arxiv"]


def track_manual_digests(state):
    if "manual_digests" not in state:
        state["manual_digests"] = {day: manual_keys(state, day) for day in state["digests"]
                                   if manual_keys(state, day)}


def reconcile_calendar(cfg, state):
    """Retire legacy automatic weekend digests; keep explicitly added papers."""
    changes = {day: manual_keys(state, day) for day in state["digests"]
               if not is_collection_day(day)
               and (state["digests"][day] != manual_keys(state, day) or not state["digests"][day])}
    if not changes:
        return
    save_json(backup_directory(cfg) / "state.json", state)
    track_manual_digests(state)
    for day, keys in changes.items():
        if keys:
            state["digests"][day] = list(keys)
        else:
            del state["digests"][day]
    # Persist before rendering, so an interrupted cleanup cannot restore the entries.
    save_state(cfg["data_dir"] / "state.json", state)


def replace_digest(cfg, state, day, keys):
    """A successful refresh replaces recommendations, retaining manual additions."""
    track_manual_digests(state)
    current = state["digests"].get(day, [])
    updated = list(dict.fromkeys(keys + manual_keys(state, day)))
    if set(current) - set(updated):
        save_json(backup_directory(cfg) / "state.json", state)
    state["digests"][day] = updated
