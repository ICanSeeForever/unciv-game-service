from app.routers import spectator as s


def test_native_vision_is_civ_specific_and_preserves_empty(monkeypatch):
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, 'compute_income_native', lambda save: {
        'Polynesia': {'visibleTiles': ['8,22', '8,19']},
        'Rome': {'visibleTiles': []},
    })
    save = {'civilizations': [{'civName': name} for name in ['Polynesia', 'Rome', 'Greece']]}
    stats = s._build_state(save, 'test', personalize=False)['civStats']
    assert stats['Polynesia']['visibleTiles'] == ['8,22', '8,19']
    assert stats['Rome']['visibleTiles'] == []
    assert 'visibleTiles' not in stats['Greece']
    raw = s._build_state(save, 'test', include_native=False, personalize=False)
    assert all('visibleTiles' not in civ for civ in raw['civStats'].values())
