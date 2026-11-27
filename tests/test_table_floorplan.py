"""player_2d_view: what the table screen may draw of a floor plan (pure)."""
from ttrpg.floorplan import player_2d_view

PLAN = {'walls': [{'x1': 0, 'y1': 0, 'x2': 4, 'y2': 0, 'show': True},
                  {'x1': 0, 'y1': 2, 'x2': 4, 'y2': 2},
                  {'x1': 7, 'y1': 7, 'x2': 8, 'y2': 7, 'show': True}],
        'doors': [{'id': 'd1', 'x1': 4, 'y1': 0, 'x2': 5, 'y2': 0}],
        'props': [{'type': 'table', 'x': 2, 'y': 1}, {'type': 'chest', 'x': 7.5, 'y': 7.5}],
        'zones': [{'name': 'secret vault'}], 'lights': [{'x': 1, 'y': 1}]}
FOG = [(6, 6, 9, 9)]


def test_only_shown_walls_by_default():
    out = player_2d_view(PLAN, FOG)
    assert out['walls'] == [PLAN['walls'][0]]
    assert out['doors'] == [] and out['props'] == []


def test_show_walls_2d_sends_all_walls_and_doors():
    out = player_2d_view({**PLAN, 'show_walls_2d': True}, FOG)
    assert out['walls'] == PLAN['walls'][:2]
    assert out['doors'] == PLAN['doors']


def test_show_props_2d_sends_props_outside_fog():
    out = player_2d_view({**PLAN, 'show_props_2d': True}, FOG)
    assert [p['type'] for p in out['props']] == ['table']


def test_never_sends_zones_or_lights():
    out = player_2d_view({**PLAN, 'show_walls_2d': True, 'show_props_2d': True}, FOG)
    assert set(out) == {'walls', 'doors', 'props'}


def test_piece_partly_in_fog_is_kept():
    plan = {'walls': [{'x1': 5, 'y1': 7, 'x2': 8, 'y2': 7, 'show': True}]}
    assert len(player_2d_view(plan, FOG)['walls']) == 1


def test_empty_or_missing_plan():
    assert player_2d_view({}, []) == {'walls': [], 'doors': [], 'props': []}
    assert player_2d_view(None, []) == {'walls': [], 'doors': [], 'props': []}
