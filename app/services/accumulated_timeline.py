"""Raw ranking-history sums bounded by an archived eligibility timeline.

History keys are turn numbers, never shifted, scaled or rounded. Before a civ's
first eligibility, absence of a capital is normal (the settler phase). Once
eligible, its first loss is permanent for this replay branch, including recapture.
A decreasing turn or changed gameId starts a fresh branch, as in deaths_timeline.
A same-turn rewind of currentPlayer discards the superseded turn phases only.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path

from app.services import deaths_timeline as dt

CHARS = dict(zip("SNCPGTFHWA", (
    "Score", "Population", "Growth", "Production", "Gold", "Territory",
    "Force", "Happiness", "Technologies", "Culture",
)))
_PATTERN = re.compile(r"([A-Za-z])(-?\d+)")
_CACHE: OrderedDict = OrderedDict()
_CACHE_MAX = 128


def frame_from_save(save: dict) -> dict:
    civs = {}
    for civ in save.get("civilizations") or []:
        name = civ.get("civName")
        if not name or name in ("Spectator", "Barbarians") or any(
                k in civ for k in dt._CITY_STATE_MARKERS):
            continue
        human = civ.get("playerType") == "Human"
        capital = any(c.get("isOriginalCapital") and c.get("foundingCiv") == name
                      for c in civ.get("cities") or [])
        history = {}
        raw_history = civ.get("statsHistory")
        for key, raw in (raw_history.items() if isinstance(raw_history, dict) else []):
            try:
                turn = int(key)
            except (TypeError, ValueError):
                continue
            if turn < 0 or not isinstance(raw, str):
                continue
            values = {CHARS[ch.upper()]: int(n) for ch, n in _PATTERN.findall(raw)
                      if ch.upper() in CHARS}
            if values:
                history[turn] = values
        civs[name] = {"eligible": human and capital, "human": human,
                      "reason": "not_human" if not human else "original_capital_lost",
                      "history": history}
    # Unciv GameInfo.nextTurn advances through this exact list and increments
    # turns when it wraps. Do not derive order from Human players: resignations
    # change that subset and would make an ordinary advance look like a rewind.
    order = tuple(c.get("civName") for c in save.get("civilizations") or [])
    current = save.get("currentPlayer")
    phase = order.index(current) if current and current in order else None
    return {"turn": int(save.get("turns") or 0), "gameId": save.get("gameId"),
            "order": order, "phase": phase, "civs": civs}


def archive_frame(path: Path) -> dict | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    save = dt._decode_archive(path)
    frame = frame_from_save(save) if save is not None else None
    _CACHE[key] = frame
    if len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)
    return frame


def _active_branch(frames: list[dict | None]) -> list[dict | None]:
    """Remove only proven same-turn rewinds, not AI restoration/recapture.

    Archives (including main-folder backups) can contain discarded attempts.
    At a backwards player step with unchanged civ order and game ID, replace
    observations at/after the restored phase. Earlier turns/phases and their
    permanent cutoffs survive. Unknown order/phase is not evidence of rollback.
    The selected snapshot bounds the input, so no later restoration can affect
    a request for the discarded snapshot itself.
    """
    branch = []
    prev = None
    for fr in frames:
        if fr is not None and prev is not None:
            same = (fr["turn"] == prev["turn"] and fr.get("gameId")
                    and fr.get("gameId") == prev.get("gameId")
                    and fr.get("order") == prev.get("order"))
            if (same and fr.get("phase") is not None and prev.get("phase") is not None
                    and fr["phase"] < prev["phase"]):
                while branch:
                    old = branch[-1]
                    if old is not None and not (
                            old["turn"] == fr["turn"]
                            and old.get("gameId") == fr["gameId"]
                            and old.get("order") == fr["order"]
                            and old.get("phase") is not None
                            and old["phase"] >= fr["phase"]):
                        break
                    branch.pop()
        branch.append(fr)
        if fr is not None:
            prev = fr
    return branch


def compute(frames: list[dict | None]) -> dict:
    """Deduplicate history by turn; latest available value wins within a branch.

    Cutoff is the first *observed* ineligible save turn, excluded from sums.
    Sparse/missing archives cannot prove the true loss time: flag incomplete.
    Histories from later archives can fill earlier missing records, but archives
    after the selected snapshot must never be supplied to this function.
    """
    states = {}
    prev = None
    uncertain = False
    for fr in _active_branch(frames):
        if fr is None:
            uncertain = True
            continue
        turn = fr["turn"]
        if prev is not None and (turn < prev["turn"] or (
                fr.get("gameId") and prev.get("gameId") and fr["gameId"] != prev["gameId"])):
            states, uncertain, prev = {}, False, None
        if prev is None:
            uncertain |= turn > 1
        elif turn > prev["turn"] + 1:
            uncertain = True
        for name in states.keys() | fr["civs"].keys():
            civ = fr["civs"].get(name)
            st = states.setdefault(name, {"started": False, "cutoff": None,
                                         "reason": None, "history": {}, "human": False})
            if civ:
                st["human"] |= civ["human"]
                # A save's own future records are not valid observations.
                st["history"].update({t: v for t, v in civ["history"].items() if t <= turn})
            if st["cutoff"] is None:
                if civ and civ["eligible"]:
                    st["started"] = True
                elif st["started"]:
                    st["cutoff"] = turn
                    st["reason"] = civ["reason"] if civ else "civilization_missing"
        prev = fr
    upper = prev["turn"] if prev else None
    result = {}
    for name, st in states.items():
        if not st["human"]:
            continue
        end = min(upper, st["cutoff"] - 1) if st["cutoff"] is not None else upper
        history = {t: v for t, v in st["history"].items() if t <= end} if st["started"] else {}
        totals = dict.fromkeys(CHARS.values(), 0)
        for values in history.values():
            for metric, value in values.items():
                totals[metric] += value
        turns = sorted(history)
        # statsHistory normally ends at save turn - 1; current-turn record is optional.
        expected_end = min(upper - 1, end)
        missing = st["started"] and (
            any(t not in history for t in range(max(0, expected_end + 1))) or
            any(len(values) != len(CHARS) for values in history.values()))
        result[name] = {"totals": totals, "firstIncludedTurn": turns[0] if turns else None,
                        "lastIncludedTurn": turns[-1] if turns else None,
                        "cutoffTurn": st["cutoff"], "reason": st["reason"],
                        "incomplete": bool(uncertain or missing)}
    return {"turn": upper, "civs": result,
            "incomplete": uncertain or any(c["incomplete"] for c in result.values())}
