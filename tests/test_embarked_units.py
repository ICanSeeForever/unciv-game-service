"""Native state, not terrain heuristics, decides the replay sprite."""
from app.routers import spectator as s


def test_embarkation_is_per_unit_and_includes_barbarians(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    tiles = []
    for x, owner, terrain, military, civilian in [
        (0, 'Barbarians', 'Coast', 'Brute', None),
        (1, 'Rome', 'Ocean', 'Warrior', None),
        (2, 'Barbarians', 'Grassland', 'Brute', None),
        (3, 'Rome', 'Coast', 'Trireme', 'Worker'),
        (4, 'Barbarians', 'Coast', 'Galley', None),
        (5, 'Rome', 'Coast', 'Water walker', None),
    ]:
        tile = {'position': {'x': x, 'y': -1}, 'baseTerrain': terrain,
                'militaryUnit': {'owner': owner, 'name': military}}
        if civilian:
            tile['civilianUnit'] = {'owner': owner, 'name': civilian}
            tile['airUnits'] = [{'owner': owner, 'name': 'Fighter'}]
        tiles.append(tile)
    save = {'civilizations': [{'civName': n} for n in ('Barbarians', 'Rome')],
            'tileMap': {'tileList': tiles}}
    income = {'Rome': {'gold': 42}, '__embarkedUnits__': {
        'Barbarians': [{'x': 0, 'y': -1, 'name': 'Brute'}],
        'Rome': [{'x': 1, 'y': -1, 'name': 'Warrior'},
                 {'x': 3, 'y': -1, 'name': 'Worker'}]}}
    monkeypatch.setattr(s, 'compute_income_native', lambda _: income)
    state = s._build_state(save, 'test', personalize=False)
    assert state['nativeStatus'] == 'ready'
    assert {(u['x'], u['name']) for u in state['units'] if u.get('embarked')} == {
        (0, 'Brute'), (1, 'Warrior'), (3, 'Worker')}
    assert state['civStats']['Rome']['income']['gold'] == 42
    assert 'Barbarians' not in state['civStats']
    # Scene and unavailable native data must not fabricate water-based guesses.
    scene = s._build_state(save, 'test', include_native=False, personalize=False)
    assert scene['nativeStatus'] == 'pending'
    assert all('embarked' not in u for u in scene['units'])
    monkeypatch.setattr(s, 'compute_income_native', lambda _: None)
    full = s._build_state(save, 'test', personalize=False)
    assert full['nativeStatus'] == 'unavailable'
    assert all('embarked' not in u for u in full['units'])
