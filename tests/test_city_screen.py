"""City screen is an additive projection, never a speculative production calculator."""
from app.routers import spectator as s


def save_with_city(**overrides):
    city = {"id": "city-uuid", "name": "Same name", "location": {"x": 1, "y": 2},
            "tiles": [{"x": 1, "y": 2}, {"x": 2}],
            "lockedTiles": [{"x": 2}], "workedTiles": [{"x": 2}],
            "cityConstructions": {"constructionQueue": ["Archer", "Granary", "Archer"],
                                  "inProgressConstructions": {"Archer": 12, "Granary": 3},
                                  "builtBuildings": ["Palace", "Great Library"]}}
    city.update(overrides)
    return {"civilizations": [{"civName": "Rome", "cities": [city]}]}


def test_save_city_identity_tiles_queue_and_unknown_metadata():
    city = s._extract_cities(save_with_city())[0]
    assert city["id"] == "city-uuid"
    assert city["ownedTiles"] == [{"x": 1, "y": 2}, {"x": 2, "y": 0}]
    assert city["lockedTiles"] == city["workedTiles"] == [{"x": 2, "y": 0}]
    assert [entry["workDone"] for entry in city["productionQueue"]] == [12, 3, 0]
    assert [entry["name"] for entry in city["productionQueue"]] == ["Archer", "Granary", "Archer"]
    assert all(entry["cost"] is None and entry["turns"] is None
               for entry in city["productionQueue"])
    assert city["construction"] == city["productionQueue"][0]
    assert city["buildings"] == ["Palace", "Great Library"]
    assert city["buildingDetails"][0]["isCapital"] is True
    assert city["buildingDetails"][1]["isWonder"] is None


def test_empty_city_and_legacy_separate_active_construction():
    city = s._extract_cities(save_with_city(id=None, cityConstructions={}))[0]
    assert city["id"] is None
    assert city["construction"] is None and city["productionQueue"] == []
    entries = s._city_queue({"currentConstructionFromQueue": "Monument",
                             "constructionQueue": ["Granary"],
                             "inProgressConstructions": {"Monument": {"value": 4}}})
    assert [entry["name"] for entry in entries] == ["Monument", "Granary"]
    assert entries[0]["workDone"] == 4


def test_native_projection_and_raw_scene_are_consistent(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    queue = [{"name": "Archer", "workDone": 12, "cost": 40, "turns": 3, "isPerpetual": False},
             {"name": "Gold", "workDone": None, "cost": None, "turns": None, "isPerpetual": True}]
    details = [{"name": "Palace", "isWonder": False, "isNationalWonder": False, "isCapital": True}]
    monkeypatch.setattr(s, 'compute_income_native', lambda save: {
        'Rome': {'cities': {'1,2': {'id': 'native-id', 'productionQueue': queue,
                                   'buildingDetails': details}}}})
    save = save_with_city()
    native = s._build_state(save, 'test')['cities'][0]
    assert native['productionQueue'] == queue
    assert native['construction'] == queue[0]
    assert native['buildingDetails'] == details
    assert native['id'] == 'native-id'
    raw = s._build_state(save, 'test', include_native=False)['cities'][0]
    assert raw['id'] == 'city-uuid'
    assert raw['construction']['cost'] is None
    assert raw['ownedTiles'] == native['ownedTiles']
    assert save['civilizations'][0]['cities'][0]['id'] == 'city-uuid'


def test_native_unavailable_does_not_invent_production(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    monkeypatch.setattr(s, 'compute_income_native', lambda save: None)
    state = s._build_state(save_with_city(), 'test')
    assert state['nativeStatus'] == 'unavailable'
    assert state['cities'][0]['construction']['cost'] is None
    assert state['cities'][0]['construction']['turns'] is None


def test_catalog_is_native_only_and_preserves_unsupported(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    catalog = [
        {'name': 'Archer', 'kind': 'unit', 'cost': 40, 'turns': 3,
         'isPerpetual': False, 'buildable': False,
         'rejectionReasons': ['Consumes [1] [Iron]']},
        {'name': 'Science', 'kind': 'project', 'cost': None, 'turns': None,
         'isPerpetual': True, 'buildable': True, 'rejectionReasons': None},
    ]
    for value in (catalog, [], None):
        monkeypatch.setattr(s, 'compute_income_native', lambda save: {
            'Rome': {'cities': {'1,2': {'productionCatalog': value}}}})
        state = s._build_state(save_with_city(), 'test')
        assert state['cities'][0]['productionCatalog'] == value
        assert s._build_state(save_with_city(), 'test', include_native=False)['cities'][0]['productionCatalog'] is None
    monkeypatch.setattr(s, 'compute_income_native', lambda save: None)
    assert s._build_state(save_with_city(), 'test')['cities'][0]['productionCatalog'] is None


def test_catalog_does_not_cross_city_or_owner(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    monkeypatch.setattr(s, 'compute_income_native', lambda save: {
        'Greece': {'cities': {'1,2': {'productionCatalog': []}}},
        'Rome': {'cities': {'2,3': {'productionCatalog': []}}}})
    assert s._build_state(save_with_city(), 'test')['cities'][0]['productionCatalog'] is None


def test_catalog_current_and_history_keep_acl(monkeypatch):
    import asyncio
    import pytest
    from fastapi import HTTPException
    from starlette.requests import Request
    monkeypatch.setattr(s, '_is_spectatable', lambda name: False)
    def never_load(*args, **kwargs):
        raise AssertionError('Denied catalog must not load a save')
    monkeypatch.setattr(s, '_backup_folder', never_load)
    for turn in ('current', '7'):
        for part in ('scene', 'full'):
            with pytest.raises(HTTPException) as exc:
                asyncio.run(s.game_state('active', Request({'type': 'http', 'headers': []}),
                                         turn=turn, snap=None, rfile=None, part=part))
            assert exc.value.status_code == 403


def test_specialists_gp_native_only_and_null_zero_distinction(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    fields = {
        'specialistDetails': [{'name': 'Scientist', 'assigned': 0, 'slots': 2,
                               'color': [0, 0, 255], 'yields': {'Science': 5},
                               'greatPersonPoints': {'Great Scientist': 3}}],
        'greatPeople': [{'name': 'Great Scientist', 'points': 0, 'rate': 0,
                         'threshold': None, 'scope': 'city', 'sources': []}],
    }
    for key, populated in fields.items():
        for value in (populated, [], None):
            monkeypatch.setattr(s, 'compute_income_native', lambda save: {
                'Rome': {'cities': {'1,2': {key: value}}}})
            save = save_with_city()
            assert s._build_state(save, 'test')['cities'][0][key] == value
            assert s._build_state(save, 'test', include_native=False)['cities'][0][key] is None
        monkeypatch.setattr(s, 'compute_income_native', lambda save: None)
        assert s._build_state(save_with_city(), 'test')['cities'][0][key] is None


def test_specialists_gp_do_not_cross_city_or_owner(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    injected = {'specialistDetails': [{'name': 'foreign'}], 'greatPeople': [{'name': 'foreign'}]}
    for native in ({'Greece': {'cities': {'1,2': injected}}},
                   {'Rome': {'cities': {'9,9': injected}}}):
        monkeypatch.setattr(s, 'compute_income_native', lambda save: native)
        city = s._build_state(save_with_city(), 'test')['cities'][0]
        assert city['specialistDetails'] is None and city['greatPeople'] is None


def test_raw_pressure_never_becomes_majority():
    for pressures in ({'Atheism': 1000, 'Sun': 100}, {'Sun': 1000, 'Moon': 900, 'Stars': 800},
                      {'Sun': {'class': 'java.lang.Integer', 'value': 1000}}, {}):
        city = s._extract_cities(save_with_city(religion={'pressures': pressures}))[0]
        assert city['religion'] is None
        assert city['religionDetails'] is None and city['borderExpansion'] is None


def test_borders_religion_native_only_zero_empty_unknown(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    borders = {'storedCulture': 0, 'culturePerTurn': 0, 'cultureToNextTile': 18,
               'turns': None, 'hasChoosableTiles': False, 'nextTile': None}
    none = {'enabled': True, 'majority': None, 'holyCityOf': None,
            'blockedHolyCity': False, 'religions': []}
    holy = {'name': '<mod religion>', 'displayName': 'Custom faith', 'iconName': 'Pantheon'}
    details = {**none, 'majority': holy, 'holyCityOf': holy, 'blockedHolyCity': True,
               'religions': [{**holy, 'followers': 0, 'pressure': 900,
                              'pressurePerTurn': 0, 'hasPressure': False}]}
    for religion in (none, details, None):
        for border in (borders, {**borders, 'cultureToNextTile': None}, None):
            native = {'religion': holy['name'] if religion is details else None,
                      'religionDetails': religion, 'borderExpansion': border}
            monkeypatch.setattr(s, 'compute_income_native', lambda save: {'Rome': {'cities': {'1,2': native}}})
            save = save_with_city(religion={'pressures': {'Wrong': 999999}})
            city = s._build_state(save, 'test')['cities'][0]
            for key, value in native.items():
                assert city[key] == value
                assert s._build_state(save, 'test', include_native=False)['cities'][0][key] is None
            assert save['civilizations'][0]['cities'][0]['religion']['pressures'] == {'Wrong': 999999}
    monkeypatch.setattr(s, 'compute_income_native', lambda save: None)
    city = s._build_state(save_with_city(), 'test')['cities'][0]
    assert all(city[k] is None for k in ('religion', 'religionDetails', 'borderExpansion'))


def test_border_religion_overlay_capture_and_city_owner_isolation(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    injected = {'religion': 'Sun', 'religionDetails': {'majority': 'Sun'}, 'borderExpansion': {'turns': 1}}
    for native in ({'Greece': {'cities': {'1,2': injected}}}, {'Rome': {'cities': {'9,9': injected}}}):
        monkeypatch.setattr(s, 'compute_income_native', lambda save: native)
        city = s._build_state(save_with_city(), 'test')['cities'][0]
        assert all(city[k] is None for k in injected)
    # Captured city's persistent ID must not permit reading the previous owner's record.
    save = save_with_city(); save['civilizations'][0]['civName'] = 'Greece'
    monkeypatch.setattr(s, 'compute_income_native', lambda save: {'Rome': {'cities': {'1,2': injected}}})
    city = s._build_state(save, 'test')['cities'][0]
    assert city['id'] == 'city-uuid' and all(city[k] is None for k in injected)
