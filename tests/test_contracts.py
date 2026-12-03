"""External-consumer contracts that must survive the port verbatim (P0 subset:
cron, browser extensions, other boxes, watchdog, forked players). Each row:
method, path, expected auth class."""
import os

import pytest

from tests.conftest import auth


def test_server_info_shape(client):
    d = client.get('/api/server-info').json()
    assert d['app'] == 'ScenePlay'
    assert set(d) == {'app', 'server_name', 'version', 'os', 'machine', 'cores', 'capabilities'}
    assert set(d['capabilities']) == {'led', 'relay'}


def test_is_alive_reports_this_process(client):
    d = client.get('/isAlive').json()
    assert d['isAlive'] == 'true' and d['pid'] == os.getpid() and 'WatchManage' in d


def test_keepmusic_get_toggles(client):
    assert client.get('/api/keepmusicplaying/on').json() == {'keep_music': 1}
    assert client.get('/api/keepmusicplaying/off').json() == {'keep_music': 0}
    r = client.post('/api/keepmusicplaying').json()
    assert r == {'keep_music': 1}
    client.get('/api/keepmusicplaying/off')


def test_receive_led_patterns_preflight_and_validation(client):
    r = client.options('/receive_led_patterns')
    assert r.status_code == 204
    assert r.headers['access-control-allow-private-network'] == 'true'
    assert 'POST' in r.headers['access-control-allow-methods']
    r = client.post('/receive_led_patterns', json={'nope': 1})
    assert r.status_code == 400 and 'patterns' in r.json()['error']
    r = client.post('/receive_led_patterns', json={'patterns': []})
    assert r.status_code == 200 and 'received' in r.json()['message']


def test_cors_header_for_extension(client):
    r = client.get('/api/server-info', headers={'Origin': 'chrome-extension://abc'})
    assert r.headers.get('access-control-allow-origin') == '*'


def test_xpi_mimetype():
    import mimetypes
    import app  # noqa: F401
    assert mimetypes.guess_type('x.xpi')[0] == 'application/x-xpinstall'


def test_chrome_extension_add_video_enqueues(client, monkeypatch):
    import routers.public as pub
    calls = []
    monkeypatch.setattr(pub, 'enqueue_single', lambda *a: calls.append(a) or 1)
    r = client.post('/api/ChromeExtensionAddVideo',
                    json={'url': 'https://youtu.be/abc123', 'flname': '', 'mediaType': 'mp3', 'scene_ID': 1})
    assert r.status_code == 200 and r.json() == 'Success'
    assert calls and calls[0][1] == 'mp3'


def test_mediameta_validation(client):
    assert client.get('/api/mediameta/bogus/1').status_code == 400
    assert client.get('/api/mediameta/music/999999').json() is None


def test_open_paths_do_not_404(client):
    for m, p in [('GET', '/api/nowplaying'), ('GET', '/api/songandvideocount'), ('GET', '/favicon.ico'),
                 ('GET', '/api/v1/health')]:
        assert client.request(m, p).status_code == 200, p


@pytest.mark.parametrize('path', ['/api/v1/events', '/api/v1/users'])
def test_api_paths_need_auth(client, path):
    assert client.get(path).status_code == 401


MIX = 'https://www.youtube.com/watch?v=LsCiaxPhtVY&list=RDEMHHxfwtKGMFvVWRp7g1ddGw&start_radio=1'


def test_in_app_importer_can_take_the_whole_list(client, monkeypatch):
    import routers.public as pub
    seen = {'single': [], 'playlist': []}
    monkeypatch.setattr(pub, 'enqueue_single', lambda *a: seen['single'].append(a) or 1)
    monkeypatch.setattr(pub, 'enqueue_playlist', lambda *a: seen['playlist'].append(a) or 1)
    base = {'URLLink': MIX, 'Media': 'mp3', 'Scene': 2}
    r = client.post('/api/v1/youtube/import', json=base)
    assert r.json()['message'] == 'Queued for download.' and len(seen['single']) == 1
    r = client.post('/api/v1/youtube/import', json={**base, 'playlist': True})
    assert 'List queued' in r.json()['message'] and seen['playlist'] == [(MIX, 'music', 2)]
    assert len(seen['single']) == 1


class _Mix:
    """Stands in for yt-dlp: YouTube lists a Mix only with a video in the URL."""
    def __init__(self, monkeypatch, refuse=()):
        import media.playlist_que as pq
        self.pq, self.urls, self.args, self.refuse = pq, [], [], refuse
        monkeypatch.setattr(pq, '_list_entries', self.run)
        monkeypatch.setattr(pq, '_stand_ins', lambda: ['dQw4w9WgXcQ', 'IzOx0X5FWrc'])

    def run(self, url, extra=()):
        from media.ytid import youtube_video_id
        self.urls.append(url)
        self.args.append(list(extra))
        vid = youtube_video_id(url)
        if not vid or vid in self.refuse:
            return 'transient', 'This playlist type is unviewable.'
        return 'ok', [{'id': vid}, {'id': 'aaaaaaaaaaa'}, {'id': 'bbbbbbbbbbb'}]


def test_mix_sent_as_a_bare_playlist_is_listed_with_a_stand_in_that_is_dropped(monkeypatch):
    m = _Mix(monkeypatch)
    status, entries = m.pq.expand_playlist('https://www.youtube.com/playlist?list=RDEMHHxfwtKGMFvVWRp7g1ddGw')
    assert status == 'ok' and [e['id'] for e in entries] == ['aaaaaaaaaaa', 'bbbbbbbbbbb']
    assert m.urls[1] == 'https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDEMHHxfwtKGMFvVWRp7g1ddGw'
    assert m.args[1] == ['--playlist-end', '51']            # 50 songs after the stand-in goes


def test_mix_falls_back_to_a_library_song_when_the_stand_in_is_gone(monkeypatch):
    m = _Mix(monkeypatch, refuse=('dQw4w9WgXcQ',))
    status, entries = m.pq.expand_playlist('https://www.youtube.com/playlist?list=RDEMHHxfwtKGMFvVWRp7g1ddGw')
    assert status == 'ok' and [e['id'] for e in entries] == ['aaaaaaaaaaa', 'bbbbbbbbbbb']


def test_mix_built_from_a_song_uses_that_song_and_keeps_it(monkeypatch):
    m = _Mix(monkeypatch)
    status, entries = m.pq.expand_playlist('https://www.youtube.com/playlist?list=RDLsCiaxPhtVY')
    assert [e['id'] for e in entries][0] == 'LsCiaxPhtVY' and len(entries) == 3
    assert m.args[1] == ['--playlist-end', '50']


def test_mix_with_its_video_is_listed_once_and_capped(monkeypatch):
    m = _Mix(monkeypatch)
    status, entries = m.pq.expand_playlist(MIX)
    assert status == 'ok' and len(m.urls) == 1 and entries[0]['id'] == 'LsCiaxPhtVY'
    assert m.args[0] == ['--playlist-end', '50']


def test_ordinary_playlists_are_untouched(monkeypatch):
    m = _Mix(monkeypatch)
    m.pq.expand_playlist('https://www.youtube.com/playlist?list=PLabc')
    assert m.urls == ['https://www.youtube.com/playlist?list=PLabc'] and m.args == [[]]


def test_a_mix_nobody_can_list_reports_the_error(monkeypatch):
    m = _Mix(monkeypatch, refuse=('dQw4w9WgXcQ', 'IzOx0X5FWrc'))
    status, err = m.pq.expand_playlist('https://www.youtube.com/playlist?list=RDEMHHxfwtKGMFvVWRp7g1ddGw')
    assert status == 'transient' and 'unviewable' in err
