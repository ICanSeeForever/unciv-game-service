"""Private successful-map receipt; never serialize through public task fields."""
from __future__ import annotations

import hashlib

from app.services.duel_wonder_policy import SOURCE_ORDER


def _wonders(save: dict) -> dict:
    tiles = save['tileMap']['tileList']
    if not isinstance(tiles, list) or not tiles:
        raise ValueError('missing map')
    result = {}
    for tile in tiles:
        # Native JSON omits even the entire default position for the origin.
        position = tile.get('position', {})
        if not isinstance(position, dict):
            raise ValueError('invalid position')
        # Unciv omits zero-valued coordinate components in native JSON.
        key = (position.get('x', 0), position.get('y', 0))
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in key):
            raise ValueError('invalid position')
        if key in result:
            raise ValueError('duplicate position')
        wonder = tile.get('naturalWonder', '')
        if not isinstance(wonder, str):
            raise ValueError('invalid wonder')
        result[key] = wonder
    return result


def successful_map_summary(task, *, original: dict, final, game_id: str, seed: int) -> None:
    """Use only this attempt's before/committed-after maps, not candidate logs.

    Call only after publication succeeds. Missing evidence is explicitly unknown,
    never an empty replacement list. Identity includes the exact published save.
    Core's append-only SQLite journal persists this event idempotently.
    """
    snapshot = hashlib.sha256(final.save_text.encode('utf-8')).hexdigest()
    event_id = f'successful_map:{game_id}:{snapshot}'
    if any(e.get('event_id') == event_id for e in task.admin_log):
        return
    replacements = None
    try:
        if final.game_id != game_id or final.save_dict.get('gameId') != game_id:
            raise ValueError('snapshot identity mismatch')
        before, after = _wonders(original), _wonders(final.save_dict)
        if before.keys() != after.keys():
            raise ValueError('map shape changed')
        changes = []
        for (x, y), source in sorted(before.items()):
            target = after[x, y]
            if source == target:
                if source in SOURCE_ORDER:
                    raise ValueError('unreplaced source')
                continue
            if source not in SOURCE_ORDER or not target or target in SOURCE_ORDER:
                raise ValueError('not a committed source replacement')
            changes.append({'source': source, 'target': target, 'x': x, 'y': y})
        replacements = changes
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    if replacements is None:
        state = 'unavailable'
        ru, en = 'Данные о заменах недоступны', 'Replacement data unavailable'
    elif replacements:
        state = 'changed'
        pairs = '; '.join(f"{r['source']} → {r['target']} ({r['x']}, {r['y']})" for r in replacements)
        ru, en = 'Выполненные замены: ' + pairs, 'Committed replacements: ' + pairs
    else:
        state = 'none'
        ru, en = 'Замен не было', 'No replacements'
    task.add_admin_event({
        'event': 'successful_map_summary', 'event_id': event_id,
        'ru': 'Admin log: Итог успешно созданной карты. ' + ru,
        'en': 'Admin log: Successfully created map summary. ' + en,
        'game_id': game_id, 'snapshot_sha256': snapshot, 'seed': seed,
        'replacement_status': state, 'replacements': replacements,
    })
    from app.services.publication_receipt import remember_publication_evidence
    remember_publication_evidence(task, final=final, receipt=task.admin_log[-1])
