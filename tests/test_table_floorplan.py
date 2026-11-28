"""player_2d_view: what the table screen may draw of a floor plan (pure)."""
import json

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


def _wall(x1, y1, x2, y2, **kw):
    return {'walls': [{'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2, 'show': True, **kw}]}


def _pts(out):
    return [(w['x1'], w['y1'], w['x2'], w['y2']) for w in out['walls']]


def test_wall_partly_in_fog_is_clipped():
    assert _pts(player_2d_view(_wall(5, 7, 8, 7), FOG)) == [(5, 7, 6, 7)]


def test_wall_under_two_touching_rects_is_clipped_by_the_union():
    fog = [(2, 4, 4, 6), (4, 4, 6, 6)]
    assert _pts(player_2d_view(_wall(0, 5, 10, 5), fog)) == [(0, 5, 2, 5), (6, 5, 10, 5)]
    assert _pts(player_2d_view(_wall(2, 5, 6, 5), fog)) == []


def test_wall_through_the_middle_of_a_rect_is_split():
    assert _pts(player_2d_view(_wall(0, 5, 10, 5), [(4, 4, 6, 6)])) == [(0, 5, 4, 5), (6, 5, 10, 5)]


def test_diagonal_wall_is_clipped():
    assert _pts(player_2d_view(_wall(0, 0, 4, 4), [(1, 1, 3, 3)])) == [(0, 0, 1, 1), (3, 3, 4, 4)]


def test_wall_touching_a_corner_is_not_clipped():
    assert _pts(player_2d_view(_wall(0, 0, 4, 4), [(4, 0, 6, 2)])) == [(0, 0, 4, 4)]


def test_clipped_door_piece_keeps_its_id():
    plan = {'show_walls_2d': True, 'doors': [{'id': 'd9', 'x1': 5, 'y1': 7, 'x2': 8, 'y2': 7}]}
    d = player_2d_view(plan, FOG)['doors']
    assert [(x['id'], x['x1'], x['x2']) for x in d] == [('d9', 5, 6)]


def test_no_fog_returns_segments_unchanged():
    plan = {**PLAN, 'show_walls_2d': True}
    out = player_2d_view(plan, [])
    assert out['walls'] == PLAN['walls'] and out['doors'] == PLAN['doors']


def test_empty_or_missing_plan():
    assert player_2d_view({}, []) == {'walls': [], 'doors': [], 'props': []}
    assert player_2d_view(None, []) == {'walls': [], 'doors': [], 'props': []}


def test_player_3d_view_sends_known_layers_cut_at_the_fog():
    from ttrpg.floorplan import player_3d_view
    fog = [(6, 6, 9, 9)]
    plan = {'schema_version': 2, 'default_wall_height_ft': 12, 'wall_style': 'stone',
            'sky': {'time': 'night'}, 'dm_notes': 'the vault is trapped', 'show_walls_2d': False,
            'walls': [{'x1': 5, 'y1': 7, 'x2': 8, 'y2': 7}, {'x1': 6.5, 'y1': 7, 'x2': 8, 'y2': 7}],
            'doors': [{'x1': 0, 'y1': 1, 'x2': 1, 'y2': 1, 'id': 'd1'},
                      {'x1': 7, 'y1': 8, 'x2': 8, 'y2': 8, 'id': 'd2'}],
            'props': [{'x': 7, 'y': 7, 'type': 'chest'}, {'x': 1, 'y': 1, 'type': 'barrel'}],
            'lights': [{'x': 7, 'y': 7, 'type': 'torch'}, {'x': 2, 'y': 2, 'type': 'lamp'}],
            'elevations': [
                {'x1': 4, 'y1': 6, 'x2': 8, 'y2': 9, 'floor_ft': -10, 'label': 'Spike pit'},
                {'x1': 7, 'y1': 7, 'x2': 8, 'y2': 8, 'floor_ft': 5, 'label': 'Altar'},
                {'shape': 'circle', 'cx': 5.5, 'cy': 5.5, 'r': 1, 'floor_ft': 3},
                {'shape': 'circle', 'cx': 1, 'cy': 1, 'r': 1, 'floor_ft': 3, 'label': 'Dais'}],
            'zones': [
                {'id': 'z1', 'name': 'Secret vault', 'floor_texture': 'gold',
                 'rects': [{'x1': 7, 'y1': 7, 'x2': 8, 'y2': 8}]},
                {'id': 'z2', 'name': 'Hall', 'floor_texture': 'stone',
                 'rects': [{'x1': 0, 'y1': 0, 'x2': 7, 'y2': 5}, {'x1': 5, 'y1': 5, 'x2': 7, 'y2': 7}]}]}
    out = player_3d_view(plan, fog)
    assert 'dm_notes' not in out and 'show_walls_2d' not in out          # unknown keys never pass
    for k in ('schema_version', 'default_wall_height_ft', 'wall_style', 'sky'):
        assert out[k] == plan[k]
    assert [(w['x1'], w['x2']) for w in out['walls']] == [(5, 6)]         # no `show` needed in 3D
    assert [d['id'] for d in out['doors']] == ['d1']
    assert [p['type'] for p in out['props']] == ['barrel']
    assert [li['type'] for li in out['lights']] == ['lamp']
    # the pit keeps only its part outside the fog; the altar and the round one touching fog go
    assert [(e.get('x1'), e.get('y1'), e.get('x2'), e.get('y2'), e.get('cx')) for e in out['elevations']] == [
        (4, 6, 6, 9, None), (None, None, None, None, 1)]
    assert [z['id'] for z in out['zones']] == ['z2']
    assert out['zones'][0]['rects'] == [{'x1': 0, 'y1': 0, 'x2': 7, 'y2': 5},
                                        {'x1': 5, 'y1': 5, 'x2': 7, 'y2': 6},
                                        {'x1': 5, 'y1': 6, 'x2': 6, 'y2': 7}]
    assert 'label' not in json.dumps(out) and 'Secret' not in json.dumps(out) and 'Hall' not in json.dumps(out)
    assert len(plan['walls']) == 2 and plan['zones'][0]['name'] == 'Secret vault'   # stored plan untouched


def test_player_3d_view_without_fog_keeps_the_geometry():
    from ttrpg.floorplan import player_3d_view
    plan = {'walls': [{'x1': 0, 'y1': 0, 'x2': 3, 'y2': 0}],
            'elevations': [{'x1': 1, 'y1': 1, 'x2': 2, 'y2': 2, 'floor_ft': 5, 'label': 'x'}],
            'zones': [{'id': 'z', 'name': 'n', 'rects': [{'x1': 0, 'y1': 0, 'x2': 3, 'y2': 3}]}]}
    out = player_3d_view(plan, [])
    assert out['walls'] == plan['walls']
    assert out['elevations'] == [{'x1': 1, 'y1': 1, 'x2': 2, 'y2': 2, 'floor_ft': 5}]
    assert out['zones'] == [{'id': 'z', 'rects': plan['zones'][0]['rects']}]


def test_player_3d_view_drops_a_turned_elevation_that_reaches_the_fog():
    from ttrpg.floorplan import player_3d_view
    fog = [(6, 0, 9, 9)]
    long_thin = {'x1': 4.5, 'y1': 0, 'x2': 5.5, 'y2': 8, 'floor_ft': -10}   # x 4.5..5.5: clear of the fog
    turned = dict(long_thin, rot=90)                                        # now spans x 1..9: under it
    clear = {'x1': 1, 'y1': 1, 'x2': 2, 'y2': 3, 'floor_ft': 5, 'rot': 45}
    out = player_3d_view({'elevations': [long_thin, turned, clear]}, fog)
    assert out['elevations'] == [long_thin, clear]
