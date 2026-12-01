import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.services import accumulated_timeline as at
from app.routers import spectator as s


def frame(turn, history=None, human=True, capital=True, game_id='a'):
    return at.frame_from_save({'turns': turn, 'gameId': game_id, 'civilizations': [{
        'civName': 'Rome', 'playerType': 'Human' if human else 'AI',
        'cities': [{'isOriginalCapital': True, 'foundingCiv': 'Rome'}] if capital else [],
        'statsHistory': history or {},
    }]})


def full(value):
    return ''.join(f'{ch}{value}' for ch in at.CHARS)


def test_raw_all_ten_negative_no_rounding_pre_settlement_and_no_future():
    res = at.compute([frame(0, {'0': full(101)}, capital=False),
                      frame(1, {'0': full(101), '1': full(-3), '2': full(999)})])
    civ = res['civs']['Rome']
    assert civ['totals'] == dict.fromkeys(at.CHARS.values(), 98)
    assert civ['cutoffTurn'] is None
    assert civ['lastIncludedTurn'] == 1
    assert not civ['incomplete']


@pytest.mark.parametrize('loss,reason', [({'capital': False}, 'original_capital_lost'),
                                       ({'human': False}, 'not_human')])
def test_first_loss_permanent_even_after_restoration(loss, reason):
    frames = [frame(0, {'0': full(1)}),
              frame(1, {'0': full(1), '1': full(100)}, **loss),
              frame(2, {'0': full(1), '1': full(100), '2': full(1000)})]
    civ = at.compute(frames)['civs']['Rome']
    assert civ['totals']['Gold'] == 1
    assert civ['cutoffTurn'] == 1
    assert civ['lastIncludedTurn'] == 0
    assert civ['reason'] == reason


@pytest.mark.parametrize('last', [frame(0, {'0': full(7)}), frame(2, {'0': full(7)}, game_id='b')])
def test_rollback_or_new_game_resets_cutoff_and_totals(last):
    civ = at.compute([frame(0, {'0': full(1)}), frame(1, capital=False), last])['civs']['Rome']
    assert civ['cutoffTurn'] is None
    assert civ['totals']['Score'] == 7


def test_missing_histories_not_fabricated_and_later_history_fills_gaps():
    res = at.compute([frame(0), None, frame(3, {'0': full(2), '2': 'G5'})])
    civ = res['civs']['Rome']
    assert civ['incomplete'] and res['incomplete']
    assert civ['totals']['Gold'] == 7 and civ['totals']['Score'] == 2
    assert civ['lastIncludedTurn'] == 2
    recovered = at.compute([frame(0), frame(1, {'0': full(2)})])
    assert not recovered['incomplete']


def test_dedup_latest_history_and_missing_civ_cutoff():
    absent = {'turn': 2, 'gameId': 'a', 'civs': {}}
    civ = at.compute([frame(0, {'0': full(1)}), frame(1, {'0': full(3)}), absent])['civs']['Rome']
    assert civ['totals']['Score'] == 3
    assert civ['reason'] == 'civilization_missing'


def test_never_eligible_and_ai_not_exposed():
    assert at.compute([frame(0, human=False)])['civs'] == {}
    civ = at.compute([frame(0, {'0': full(1)}, capital=False)])['civs']['Rome']
    assert civ['cutoffTurn'] is None and civ['lastIncludedTurn'] is None


def test_endpoint_auth_and_selected_rotation_upper_bound(tmp_path, monkeypatch):
    import os
    main, rot = tmp_path / 'game', tmp_path / 'rotate'
    main.mkdir(); rot.mkdir()
    paths = [main / '0_a.tar.gz', rot / '1_b.tar.gz', main / '2_c.tar.gz', main / '3_d.tar.gz']
    for i, p in enumerate(paths):
        p.touch(); os.utime(p, (i + 1, i + 1))
    monkeypatch.setattr(s, '_backup_folder', lambda _: main)
    monkeypatch.setattr(s, '_rotate_folder', lambda _: rot)
    monkeypatch.setattr(s, '_extract_rotate_save', lambda *_: {})
    monkeypatch.setattr(at, 'archive_frame', lambda p: frame(paths.index(p),
                        {str(i): full(1) for i in range(paths.index(p))}, capital=p != paths[1]))
    monkeypatch.setattr(s, '_spectate_allowed', lambda *_: False)
    req = Request({'type': 'http', 'headers': []})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(s.game_accumulated('game', req, turn='2', snap=1, rfile=None))
    assert exc.value.status_code == 403
    monkeypatch.setattr(s, '_spectate_allowed', lambda *_: True)
    result = asyncio.run(s.game_accumulated('game', req, turn='2', snap=1, rfile=None))
    assert result['turn'] == 2
    assert result['civs']['Rome']['cutoffTurn'] == 1  # intermediate rotation used
    assert result['civs']['Rome']['totals']['Score'] == 1
    selected = asyncio.run(s.game_accumulated('game', req, turn='current', snap=2, rfile=paths[1].name))
    assert selected['turn'] == 1  # rfile wins even over current
    monkeypatch.setattr(s, '_load_current', AsyncMock(return_value=({'turns': 0}, 'id', None)))
    live = asyncio.run(s.game_accumulated('game', req, turn='current', snap=2, rfile=None))
    assert live['turn'] == 0 and live['civs'] == {}  # rollback discards old branch


def phased_frame(turn, phase, **kwargs):
    fr = frame(turn, **kwargs)
    fr.update(order=('Rome', 'Greece', 'Egypt'), phase=phase)
    return fr


@pytest.mark.parametrize('loss', [{'human': False}, {'capital': False}])
def test_same_turn_rewind_discards_abandoned_cutoff_and_history(loss):
    before = phased_frame(0, 0, history={'0': full(1)})
    initial = phased_frame(1, 0, history={'0': full(2)}, **loss)
    abandoned = phased_frame(1, 2, history={'0': full(999), '1': full(999)}, **loss)
    restored = phased_frame(1, 0, history={'0': full(3)})
    # The discarded branch remains correct when selected before the rewind.
    assert at.compute([before, initial, abandoned])['civs']['Rome']['cutoffTurn'] == 1
    civ = at.compute([before, initial, abandoned, restored])['civs']['Rome']
    assert civ['cutoffTurn'] is None
    assert civ['totals']['Gold'] == 3  # abandoned values must not leak either
    assert civ['lastIncludedTurn'] == 0


@pytest.mark.parametrize('loss', [{'human': False}, {'capital': False}])
def test_rewind_keeps_losses_before_restored_phase_or_turn(loss):
    before = phased_frame(0, 0, history={'0': full(1)})
    lost = phased_frame(1, 0, **loss)
    later = phased_frame(1, 2)
    restored = phased_frame(1, 1)
    assert at.compute([before, lost, later, restored])['civs']['Rome']['cutoffTurn'] == 1
    lost['turn'] = 0
    assert at.compute([before, lost, later, restored])['civs']['Rome']['cutoffTurn'] == 0


@pytest.mark.parametrize('change', ['advance', 'same_phase', 'unknown', 'reordered'])
def test_restoration_without_proven_rewind_does_not_clear_cutoff(change):
    before = phased_frame(0, 0)
    lost = phased_frame(1, 1, human=False)
    restored = phased_frame(1, 0)
    if change == 'advance':
        restored['phase'] = 2
    elif change == 'same_phase':
        restored['phase'] = 1
    elif change == 'unknown':
        restored['phase'] = None
    else:
        restored['order'] = ('Greece', 'Rome', 'Egypt')
    assert at.compute([before, lost, restored])['civs']['Rome']['cutoffTurn'] == 1


def test_missing_player_type_is_ai_and_phase_uses_full_civ_order():
    save = {'turns': 1, 'currentPlayer': 'Rome', 'civilizations': [
        {'civName': 'Barbarians'}, {'civName': 'Greece'},
        {'civName': 'Rome', 'cities': [{'isOriginalCapital': True, 'foundingCiv': 'Rome'}]},
    ]}
    fr = at.frame_from_save(save)
    assert fr['phase'] == 2
    assert not fr['civs']['Rome']['human']
    assert not fr['civs']['Rome']['eligible']
