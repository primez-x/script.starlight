"""Failure inventory, written before runtime code.

Queue: stale data after stop/seek/queue edits; unknown duration; pause drift;
repeat-one false promises; repeat-all wrap; sparse Spotify tags; stale hooks;
RPC faults; needless near-second queries outside the countdown; shutdown leaks.
Actions: missing current ID; incorrect playlist fallback; route injection;
ambiguous artist/album identity; track changes during lookup; local music routes.
Search: wrong word boundary; unstable ties; watched-first order; source mixing;
missing pagination; unavailable providers; stale requests; invalid playback IDs;
empty query; malformed input; unsupported commands; unbounded control IDs;
live query whitespace loss; delayed query overwrite; relay music metadata loss;
old music queue resumes after Search playback; wrong playlist position;
stale delayed start overwrites a token; stale late stage replaces newer results;
old cleanup clears newer Busy; page closes before helper start; debounce abort;
partial provider failure; missing or invalid request/flags cause side effects;
terminal helper errors; response row limits hide actual counts;
relay content probes; provider resolution bypass; invalid input clears a queue.
Performance: queue reads at 1 Hz during a countdown; a stale cached queue item after a
playlist edit or expiry; busy polls while idle or paused; countdown ticks off the second;
redundant property writes; a lost property never written again; a first clear skipped.
Single-word filters across every word; accented or punctuated words in the library
filter; RPCs for empty libraries; first pages sent one by one; a malformed batch reply
failing every source; unbounded cast pages; one-letter cast scans; provider order
changed by thread timing; a debounce on Recent clicks; Window handles in selection;
serial artist detail reads. Service: commands from other senders, unknown commands or
bad data; work on the notification thread; Player and Playlist wake-ups lost.
Dispatch: cold commands importing unrelated modules.
"""
import importlib
import json
from pathlib import Path
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

from fakes import Kodi

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class RuntimeCase(unittest.TestCase):
    def setUp(self):
        self.kodi = Kodi().install()
        for name in list(sys.modules):
            if name.startswith('resources.lib.') or name == 'default':
                del sys.modules[name]

    def module(self, name):
        return importlib.import_module('resources.lib.' + name)

    @property
    def home(self):
        return self.kodi.window(10000)


class QueueCase(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.queue = [
            {'file': 'current.flac', 'title': 'Current'},
            {'file': 'next.flac', 'title': 'Next', 'artist': ['A', 'B'],
             'album': 'Album', 'art': {'thumb': 'cover.jpg'}},
        ]
        self.state = {'playlistid': 0, 'position': 0, 'repeat': 'off', 'speed': 1,
                      'time': {'minutes': 3, 'seconds': 46},
                      'totaltime': {'minutes': 4}}
        self.kodi.responses = {
            'Player.GetActivePlayers': {'result': [{'playerid': 0, 'type': 'audio'}]},
            'Player.GetProperties': lambda p: {'result': dict(self.state)},
            'Playlist.GetItems': self.items,
        }

    def items(self, params):
        start, end = params['limits']['start'], params['limits']['end']
        return {'result': {'items': self.queue[start:end], 'limits': {
            'start': start, 'end': min(end, len(self.queue)), 'total': len(self.queue)}}}

    def service(self):
        return self.module('nexttrack').NextTrackService()


class QueueTests(QueueCase):
    def test_last_fifteen_seconds_publish_metadata_and_real_countdown(self):
        service = self.service()
        self.assertEqual(service.refresh(), 1)
        expected = {'Title': 'Next', 'Artist': 'A / B', 'Album': 'Album',
                    'Art': 'cover.jpg', 'Remaining': '14', 'Active': 'true',
                    'Progress': '93', 'Available': 'true'}
        for name, value in expected.items():
            self.assertEqual(self.home.getProperty('Starlight.NextTrack.' + name), value)
        self.state['time']['seconds'] = 49
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Remaining'), '11')

    def test_away_from_end_uses_five_seconds_and_hides_pill(self):
        self.state['time'] = {'seconds': 10}
        self.assertEqual(self.service().refresh(), 5)
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Active'), '')
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Next')

    def test_schedule_lands_on_fifteen_second_boundary(self):
        self.state['time'] = {'minutes': 3, 'seconds': 44, 'milliseconds': 500}
        self.assertEqual(self.service().refresh(), .5)

    def test_pause_keeps_countdown_and_seek_rearms(self):
        service = self.service()
        service.refresh()
        self.state['speed'] = 0
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Remaining'), '14')
        self.state['time'] = {'minutes': 1}
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Active'), '')
        self.state['time'] = {'minutes': 3, 'seconds': 50}
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Active'), 'true')

    def test_stop_error_unknown_duration_and_wrong_skin_clear_properties(self):
        service = self.service()
        service.refresh()
        self.state['totaltime'] = {}
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Active'), '')
        self.state['totaltime'] = {'minutes': 4}
        service.refresh()
        self.kodi.responses['Player.GetActivePlayers'] = {'error': {'code': -1}}
        service.refresh()
        self.assertFalse(any(key.startswith('Starlight.NextTrack.') for key in self.home.props))
        self.kodi.skin = 'skin.other'
        self.assertEqual(service.refresh(), 5)
        self.assertFalse(self.home.props)

    def test_repeat_one_and_last_track_clear_stale_hooks(self):
        service = self.service()
        service.refresh()
        self.state['repeat'] = 'one'
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), '')
        self.state.update(repeat='off', position=1)
        self.home.setProperty('Spotify.NextTrackTitle', 'Stale')
        self.home.setProperty('Spotify.CurrentTrackId', 'current')
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), '')

    def test_repeat_all_wraps_and_queue_edits_replace_metadata(self):
        self.state.update(repeat='all', position=1)
        service = self.service()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Current')
        self.state['position'] = 0
        self.queue[1]['title'] = 'Replacement'
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Replacement')

    def test_sparse_spotify_queue_uses_only_matching_hooks(self):
        self.queue[1] = {'file': 'http://127.0.0.1:8099/track/nextid/200000ms.xwav'}
        for name, value in {'CurrentTrackId': 'currentid', 'NextTrackFile': self.queue[1]['file'],
                            'NextTrackTitle': 'Hook title', 'NextTrackArtist': 'Hook artist',
                            'NextTrackThumb': 'hook.jpg'}.items():
            self.home.setProperty('Spotify.' + name, value)
        service = self.service()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Hook title')
        self.home.setProperty('Spotify.NextTrackFile', 'different')
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), '')

    def test_file_without_playlist_art_uses_kodi_folder_art(self):
        # Playlist.GetItems fills art only for library items; Kodi's player labels also find folder art.
        del self.queue[1]['art']
        self.kodi.labels['MusicPlayer.offset(1).Cover'] = '/music/album/folder.jpg'
        self.service().refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Art'), '/music/album/folder.jpg')

    def test_kodi_default_cover_is_not_published_as_art(self):
        del self.queue[1]['art']
        self.kodi.labels['MusicPlayer.offset(1).Cover'] = 'DefaultAlbumCover.png'
        self.service().refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Art'), '')

    def test_offset_fallback_and_shutdown_cleanup(self):
        self.kodi.responses['Player.GetProperties'] = {'error': {'code': -1}}
        self.kodi.labels.update({'MusicPlayer.offset(1).Title': 'Offset',
                                 'Player.TimeRemaining(ss)': '12'})
        service = self.service()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Offset')
        service.clear()
        self.assertFalse(self.home.props)


class QueuePerformanceTests(QueueCase):
    def gets(self):
        return [call for call in self.kodi.calls if call['method'] == 'Playlist.GetItems']

    def count_writes(self):
        writes = []
        original = self.home.setProperty

        def counted(name, value):
            writes.append(name)
            original(name, value)
        self.home.setProperty = counted
        return writes

    def test_countdown_reuses_the_cached_next_item_until_the_queue_changes(self):
        service = self.service()
        service.refresh()
        for seconds in (47, 48, 49):
            self.state['time']['seconds'] = seconds
            service.refresh()
        self.assertEqual(len(self.gets()), 1)
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Remaining'), '11')
        self.queue[1]['title'] = 'Edited'
        service.invalidate()
        service.refresh()
        self.assertEqual(len(self.gets()), 2)
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Edited')

    def test_cached_next_item_expires_without_a_notification(self):
        nexttrack = self.module('nexttrack')
        service = self.service()
        service.refresh()
        self.queue[1]['title'] = 'Swapped'
        with patch.object(nexttrack.time, 'monotonic', return_value=time.monotonic() + nexttrack.QUEUE_TTL + 1):
            service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Swapped')

    def test_monitor_invalidates_and_wakes_on_player_and_playlist_notifications(self):
        nexttrack = self.module('nexttrack')
        service = self.service()
        monitor = nexttrack.QueueMonitor()
        monitor.service = service
        monitor.dirty = False
        monitor.onNotification('xbmc', 'Playlist.OnAdd', '{}')
        self.assertTrue(monitor.dirty)
        self.assertEqual(service.generation, 1)
        monitor.dirty = False
        monitor.onNotification('xbmc', 'GUI.OnScreensaverActivated', '{}')
        self.assertFalse(monitor.dirty)

    def test_idle_and_paused_playback_back_off(self):
        nexttrack = self.module('nexttrack')
        service = self.service()
        monitor = nexttrack.QueueMonitor()
        monitor.service = service
        self.state['speed'] = 0
        monitor.onNotification('xbmc', 'Player.OnPause', '{}')
        self.assertEqual(service.refresh(), nexttrack.IDLE)
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Remaining'), '14')
        self.kodi.responses['Player.GetActivePlayers'] = {'result': [{'playerid': 1, 'type': 'video'}]}
        self.assertEqual(service.refresh(), nexttrack.IDLE)
        self.assertFalse(any(key.startswith('Starlight.NextTrack.') for key in self.home.props))

    def test_buffering_keeps_the_active_cadence_until_a_pause_event(self):
        # Kodi reports speed 0 while audio buffers. Only Player.OnPause means the user paused.
        nexttrack = self.module('nexttrack')
        service = self.service()
        monitor = nexttrack.QueueMonitor()
        monitor.service = service
        self.state['speed'] = 0
        self.assertEqual(service.refresh(), 1)
        self.state['time'] = {'seconds': 10}
        self.assertEqual(service.refresh(), 5)
        monitor.onNotification('xbmc', 'Player.OnPause', '{}')
        self.assertEqual(service.refresh(), nexttrack.IDLE)
        for event in ('Player.OnResume', 'Player.OnPlay', 'Player.OnStop'):
            monitor.onNotification('xbmc', 'Player.OnPause', '{}')
            monitor.onNotification('xbmc', event, '{}')
            with self.subTest(event=event):
                self.assertEqual(service.refresh(), 5)

    def test_countdown_wakes_on_the_next_whole_second(self):
        self.state['time'] = {'minutes': 3, 'seconds': 46, 'milliseconds': 700}
        delay = self.service().refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Remaining'), '14')
        self.assertAlmostEqual(delay, .3, places=6)

    def test_unchanged_values_are_not_written_again_and_lost_values_return(self):
        service = self.service()
        service.refresh()
        writes = self.count_writes()
        service.refresh()
        self.assertEqual(writes, [])
        self.state['time']['seconds'] = 47
        service.refresh()
        self.assertEqual(sorted(writes), ['Starlight.NextTrack.Progress', 'Starlight.NextTrack.Remaining'])
        self.home.props.clear()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Title'), 'Next')
        self.assertEqual(self.home.getProperty('Starlight.NextTrack.Active'), 'true')

    def test_first_clear_removes_stale_properties_and_a_second_clear_is_free(self):
        self.home.setProperty('Starlight.NextTrack.Title', 'Stale from a crash')
        service = self.service()
        service.clear()
        self.assertFalse(self.home.props)
        reads = []
        self.home.getProperty = lambda name: reads.append(name) or ''
        service.clear()
        self.assertEqual(reads, [])


class ServiceTests(RuntimeCase):
    def setUp(self):
        super().setUp()
        for name in ('service',):
            sys.modules.pop(name, None)
        addon, vfs = types.ModuleType('xbmcaddon'), types.ModuleType('xbmcvfs')
        addon.Addon = lambda name: types.SimpleNamespace(getSetting=lambda key: '', setSetting=lambda key, value: None)
        vfs.translatePath = lambda path: '/nonexistent/' + path
        vfs.File = lambda name: (_ for _ in ()).throw(OSError(name))
        modules = patch.dict(sys.modules, xbmcaddon=addon, xbmcvfs=vfs)
        modules.start()
        self.addCleanup(modules.stop)
        self.service = importlib.import_module('service')
        self.ran = []
        self.done = threading.Event()

        def main(argv):
            self.ran.append((argv, threading.current_thread() is threading.main_thread()))
            self.done.set()
        default = importlib.import_module('default')
        patcher = patch.object(default, 'main', main)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.monitor = self.service.ServiceMonitor()
        self.monitor.service = self.module('nexttrack').NextTrackService()
        self.addCleanup(self.monitor.close)

    def notify(self, sender, method, data='null'):
        self.done.clear()
        self.monitor.onNotification(sender, method, data)

    def test_allowed_commands_run_off_the_notification_thread(self):
        for command in ('theme.restore', 'config.repair', 'config.focus', 'music.like'):
            self.notify('script.starlight', 'Other.' + command)
            self.assertTrue(self.done.wait(2))
        self.notify('script.starlight', 'Other.search', json.dumps({'request': '100.1', 'plex': 'true'}))
        self.assertTrue(self.done.wait(2))
        self.assertEqual([argv for argv, main in self.ran], [
            ['theme.restore'], ['config.repair'], ['config.focus'], ['music.like'],
            ['search', 'request=100.1', 'plex=true']])
        self.assertFalse(any(main for argv, main in self.ran))

    def test_other_senders_unknown_commands_and_bad_data_run_nothing(self):
        self.notify('skin.starlight', 'Other.music.like')
        self.notify('script.starlight', 'Other.config.hubs')
        self.notify('script.starlight', 'Other.theme')
        self.notify('script.starlight', 'Other.search', '[1]')
        self.notify('script.starlight', 'Other.search', '{"request": 1}')
        self.notify('script.starlight', 'Other.search', 'not json')
        self.monitor.serial.submit(lambda: None).result(2)
        self.assertEqual(self.ran, [])

    def test_theme_refresh_forces_the_next_theme_tick(self):
        self.assertFalse(self.monitor.take_theme())
        self.notify('script.starlight', 'Other.theme.refresh')
        self.assertTrue(self.monitor.take_theme())
        self.assertFalse(self.monitor.take_theme())
        self.assertEqual(self.ran, [])

    def test_player_notifications_still_wake_the_queue(self):
        self.monitor.take_queue()
        self.notify('xbmc', 'Player.OnPlay', '{}')
        self.assertTrue(self.monitor.take_queue())
        self.assertFalse(self.monitor.take_queue())

    def test_library_changes_and_playback_stop_expire_the_home_board(self):
        for method in ('VideoLibrary.OnUpdate', 'VideoLibrary.OnRemove', 'VideoLibrary.OnScanFinished',
                       'AudioLibrary.OnUpdate', 'AudioLibrary.OnRemove', 'AudioLibrary.OnScanFinished',
                       'Player.OnStop'):
            self.home.setProperty('Starlight.Board.Token', 'warm')
            self.notify('xbmc', method, '{}')
            with self.subTest(method=method):
                self.assertEqual(self.home.getProperty('Starlight.Board.Token'), '')
        # Other events keep the 15-second board snapshot warm.
        for method in ('Player.OnPlay', 'Player.OnPause', 'GUI.OnScreensaverActivated', 'VideoLibrary.OnCleanStarted'):
            self.home.setProperty('Starlight.Board.Token', 'warm')
            self.notify('xbmc', method, '{}')
            with self.subTest(method=method):
                self.assertEqual(self.home.getProperty('Starlight.Board.Token'), 'warm')

    def run_service(self, ticks=1, during=None):
        seen = []

        class Monitor(self.service.ServiceMonitor):
            def abortRequested(self):
                return False

            def waitForAbort(inner, timeout):
                seen.append(during() if during else None)
                return len(seen) >= ticks

        with patch.object(self.service, 'ServiceMonitor', Monitor):
            self.service.run()
        return seen

    def test_the_service_announces_while_listening_and_repairs_once_at_start(self):
        live = self.run_service(during=lambda: self.home.getProperty('Starlight.Service'))
        self.assertTrue(live[0], 'The skin cannot tell the service is listening')
        self.assertEqual(self.home.getProperty('Starlight.Service'), '')
        self.assertTrue(self.done.wait(2))
        self.assertEqual([argv for argv, main in self.ran], [['config.repair']])

    def test_another_skin_gets_no_startup_repair(self):
        self.kodi.skin = 'skin.other'
        self.run_service()
        self.assertFalse(self.done.wait(.2))
        self.assertEqual(self.ran, [])

    def test_a_stopping_service_keeps_a_newer_service_announcement(self):
        def replaced():
            self.home.setProperty('Starlight.Service', 'newer')
        self.run_service(during=replaced)
        self.assertEqual(self.home.getProperty('Starlight.Service'), 'newer')

    def test_a_failing_refresh_never_stops_the_service_loop(self):
        logged = []
        sys.modules['xbmc'].log = lambda message, level=0: logged.append((message, level))
        ticks = []

        class Monitor(self.service.ServiceMonitor):
            def abortRequested(self):
                return False

            def waitForAbort(self, timeout):
                ticks.append(timeout)
                return len(ticks) >= 6

        def broken(*args, **kwargs):
            raise KeyError('theme')

        def stuck():
            raise RuntimeError('queue')

        with patch.object(self.service, 'ServiceMonitor', Monitor), \
                patch.object(self.service.ThemeService, 'refresh', broken), \
                patch.object(self.module('nexttrack').NextTrackService, 'refresh', lambda service: stuck()):
            self.service.run()
        self.assertEqual(len(ticks), 6)
        # A failed queue refresh waits before the next try instead of a busy loop.
        self.assertTrue(all(timeout >= .25 for timeout in ticks))
        errors = [message for message, level in logged if level == sys.modules['xbmc'].LOGERROR]
        # The same error is logged once, not on every tick.
        self.assertEqual(len(errors), 2)
        self.assertTrue(any('KeyError' in message for message in errors))
        self.assertTrue(any('RuntimeError' in message for message in errors))

    def test_keymap_sync_writes_while_starlight_runs_and_cleans_up_on_skin_switch(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            sys.modules['xbmcvfs'].translatePath = lambda path: root if path == 'special://profile/' else '/nonexistent/' + path
            keymaps = Path(root) / 'keymaps'
            keymaps.mkdir()
            user_keymap = keymaps / 'gen.xml'
            user_keymap.write_text('<keymap/>', encoding='utf-8')
            target = keymaps / self.service.KEYMAP_NAME

            def step():
                if len(ticks) == 1:
                    self.kodi.skin = 'skin.other'
                elif len(ticks) == 3:
                    self.kodi.skin = 'skin.starlight'
                ticks.append(target.is_file())

            ticks = []
            self.run_service(ticks=5, during=step)
            self.assertEqual(ticks, [True, True, False, False, True])
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(encoding='utf-8'), self.service.KEYMAP_XML)
            self.assertEqual(user_keymap.read_text(encoding='utf-8'), '<keymap/>')
            # ReloadKeymaps fires once on install, once on removal, and once on reinstall.
            self.assertEqual(self.kodi.builtins.count('Action(ReloadKeymaps)'), 3)

            # A second run with the matching file already on disk does not reload keymaps again.
            self.kodi.builtins.clear()
            self.run_service(ticks=2)
            self.assertEqual(self.kodi.builtins.count('Action(ReloadKeymaps)'), 0)


class LazyDispatchTests(RuntimeCase):
    def loaded(self):
        return {name for name in ('actions', 'search', 'themes', 'config_ui', 'config')
                if 'resources.lib.' + name in sys.modules}

    def test_cold_commands_import_only_their_module(self):
        # Drop the packages too: a stale submodule attribute would bypass sys.modules.
        for name in ('resources', 'resources.lib'):
            sys.modules.pop(name, None)
        default = importlib.import_module('default')
        self.assertEqual(self.loaded(), set())
        self.kodi.conditions.add('Player.HasAudio')
        with self.assertRaises(ValueError):
            default.dispatch(['music.like'])
        self.assertEqual(self.loaded(), {'actions'})
        with self.assertRaises(ValueError):
            default.dispatch(['music.unknown'])
        with self.assertRaises(ValueError):
            default.dispatch(['spotify'])

    def test_main_reports_errors_for_an_explicit_argv(self):
        default = importlib.import_module('default')
        default.main(['unknown'])
        self.assertEqual(self.kodi.notices[0][1], 'Unknown Starlight command.')


class ActionTests(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.kodi.conditions.add('System.HasAddon(plugin.audio.spotifykodiconnect)')
        self.kodi.conditions.add('Player.HasAudio')
        self.track = '0123456789ABCDEFGHIJKL'
        self.home.setProperty('Spotify.CurrentTrackId', self.track)

    def test_playlist_receives_current_track_explicitly(self):
        self.module('actions').run('spotify.playlist', {})
        self.assertEqual(self.kodi.builtins, [
            'RunPlugin(plugin://plugin.audio.spotifykodiconnect/?action=add_track_to_playlist&trackid=0123456789ABCDEFGHIJKL)'])

    def test_like_and_radio_routes(self):
        actions = self.module('actions')
        actions.run('music.like', {})
        actions.run('spotify.radio', {})
        self.assertEqual(self.kodi.builtins, [
            'NotifyAll(plugin.audio.spotifykodiconnect,Other.ToggleLike)',
            'ActivateWindow(Music,"plugin://plugin.audio.spotifykodiconnect/?action=browse_radio&trackid=0123456789ABCDEFGHIJKL",return)'])

    def test_artist_album_and_follow_accept_valid_ids(self):
        actions = self.module('actions')
        actions.run('music.artist', {'artistid': self.track})
        actions.run('music.album', {'albumid': self.track})
        actions.run('spotify.follow', {'artistid': self.track})
        self.assertEqual(self.kodi.builtins, [
            'ActivateWindow(Music,"plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_everything&artistid=0123456789ABCDEFGHIJKL",return)',
            'ActivateWindow(Music,"plugin://plugin.audio.spotifykodiconnect/?action=browse_album&albumid=0123456789ABCDEFGHIJKL",return)',
            'RunPlugin(plugin://plugin.audio.spotifykodiconnect/?action=follow_artist&artistid=0123456789ABCDEFGHIJKL)'])

    def test_missing_or_malicious_id_never_executes(self):
        actions = self.module('actions')
        self.home.clearProperty('Spotify.CurrentTrackId')
        with self.assertRaises(ValueError):
            actions.run('spotify.playlist', {})
        self.home.setProperty('Spotify.CurrentTrackId', self.track)
        with self.assertRaises(ValueError):
            actions.run('spotify.follow', {'artistid': 'x),Quit()'})
        self.assertFalse(self.kodi.builtins)

    def test_artist_lookup_uses_exact_name_and_trusted_route(self):
        self.kodi.labels['MusicPlayer.Artist'] = 'Tycho'
        self.kodi.responses['Files.GetDirectory'] = {'result': {'files': [
            {'label': 'Tycho tribute', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_everything&artistid=1111111111111111111111'},
            {'label': 'Tycho', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_everything&artistid=2222222222222222222222'},
        ]}}
        self.module('actions').run('spotify.follow', {})
        self.assertEqual(self.kodi.builtins, ['RunPlugin(plugin://plugin.audio.spotifykodiconnect/?action=follow_artist&artistid=2222222222222222222222)'])

    def test_lookup_track_change_cancels_follow(self):
        self.kodi.labels['MusicPlayer.Artist'] = 'Tycho'
        def respond(params):
            self.home.setProperty('Spotify.CurrentTrackId', '3333333333333333333333')
            return {'result': {'files': [{'label': 'Tycho', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_everything&artistid=2222222222222222222222'}]}}
        self.kodi.responses['Files.GetDirectory'] = respond
        with self.assertRaises(ValueError):
            self.module('actions').run('spotify.follow', {})
        self.assertFalse(self.kodi.builtins)

    def test_local_multi_artist_choice_reads_artist_names_in_one_batch(self):
        self.home.clearProperty('Spotify.CurrentTrackId')
        self.kodi.labels['MusicPlayer.DBID'] = '7'
        self.kodi.selection = 1
        self.kodi.responses['AudioLibrary.GetSongDetails'] = {'result': {'songdetails': {'artistid': [8, 9], 'albumid': 9}}}
        self.kodi.responses['AudioLibrary.GetArtistDetails'] = lambda p: {'result': {'artistdetails': {
            'label': 'Artist %d' % p['artistid']}}}
        self.module('actions').run('music.artist', {})
        self.assertEqual(self.kodi.batches, [['AudioLibrary.GetArtistDetails'] * 2])
        self.assertEqual(self.kodi.builtins, ['ActivateWindow(Music,"musicdb://artists/9/",return)'])

    def test_local_artist_album_use_database_ids(self):
        self.home.clearProperty('Spotify.CurrentTrackId')
        self.kodi.labels['MusicPlayer.DBID'] = '7'
        self.kodi.responses['AudioLibrary.GetSongDetails'] = {'result': {'songdetails': {'artistid': [8], 'albumid': 9}}}
        actions = self.module('actions')
        actions.run('music.artist', {})
        actions.run('music.album', {})
        self.assertEqual(self.kodi.builtins, [
            'ActivateWindow(Music,"musicdb://artists/8/",return)',
            'ActivateWindow(Music,"musicdb://albums/9/",return)'])


class SearchTests(RuntimeCase):
    def record(self, title, kind='movie', source='library', ident=1, **extra):
        return {'title': title, 'type': kind, 'source': source, 'id': str(ident), **extra}

    def test_word_start_ranking_status_and_separate_plex_row(self):
        search = self.module('search')
        records = [self.record('Dune', ident=3, playcount=2),
                   self.record('Dune Messiah', ident=2),
                   self.record('Dune Part Two', ident=1, resume={'position': 10}),
                   self.record('Dune actor', kind='person', ident=4),
                   self.record('Dune collection', kind='set', ident=5),
                   self.record('Redune', ident=6),
                   self.record('Dune online', source='plex', ident=7),
                   self.record('Dune song', kind='song', source='spotify', ident=8)]
        rows = search.rank('dun', records)
        self.assertEqual([r['id'] for r in rows['top']], ['1', '2', '8', '3', '4', '5'])
        self.assertEqual([r['id'] for r in rows['plex']], ['7'])
        self.assertEqual([r['id'] for r in rows['movies']], ['1', '2', '3'])

    def test_unicode_word_boundaries_and_deterministic_ties(self):
        search = self.module('search')
        records = [self.record('Étoile: Lune', ident=2), self.record('Étoile Lune', ident=1)]
        for values in (records, list(reversed(records))):
            self.assertEqual([r['id'] for r in search.rank('eto lu', values)['top']], ['1', '2'])
        self.assertFalse(search.rank('toile', records)['top'])
        self.assertFalse(search.rank('', records)['top'])

    def test_album_candidates_use_the_kodi_album_filter(self):
        def albums(params):
            if params['filter'] != {'field':'album', 'operator':'contains', 'value':'Dune'}:
                return {'error': {'code': -32602}}
            return {'result': {'albums': [{'albumid': 7, 'title':'Dune soundtrack'}]}}
        self.kodi.responses['AudioLibrary.GetSongs'] = {'result': {}}
        self.kodi.responses['AudioLibrary.GetArtists'] = {'result': {}}
        self.kodi.responses['AudioLibrary.GetAlbums'] = albums
        records, errors = self.module('search').collect('Dune', False, False)
        self.assertNotIn('music', errors)
        self.assertIn('Dune soundtrack', [record['title'] for record in records])

    def test_pagination_and_failure_preserve_other_local_sources(self):
        self.kodi.responses['VideoLibrary.GetMovies'] = lambda p: {'result': {'movies': [
            {'movieid': p['limits']['start'] + 1, 'title': 'Dune', 'resume': {'position': 0}, 'playcount': 0}],
            'limits': {'total': 2, 'start': p['limits']['start'], 'end': p['limits']['start'] + 1}}}
        self.kodi.responses['AudioLibrary.GetSongs'] = {'error': {'code': -1}}
        records, errors = self.module('search').collect('dune', False, False)
        self.assertEqual([r['id'] for r in records if r['type'] == 'movie'], ['1', '2'])
        self.assertIn('music', errors)
        self.assertFalse(any(c['method'] == 'Files.GetDirectory' for c in self.kodi.calls))

    def test_selection_reads_native_record_with_an_empty_wrapper(self):
        self.kodi.responses['Player.Open'] = {'result': 'OK'}
        record = self.record('Dune song', kind='song', ident=27)
        self.kodi.labels['Container(614).ListItem.Property(Starlight.Search.Record)'] = json.dumps(record)
        self.home.setProperty('Starlight.Search.Query', 'dune')
        self.module('search').select({'window': '11100', 'control': '614'})
        self.assertEqual(self.kodi.calls[-1]['params'], {'item': {'songid': 27}})
        self.assertEqual(json.loads(self.home.getProperty('Starlight.Search.Recent')), ['dune'])

    def test_empty_native_selection_has_no_action_or_recent_query(self):
        self.home.setProperty('Starlight.Search.Query', 'dune')
        self.module('search').select({'window': '11100', 'control': '614'})
        self.assertFalse(self.kodi.calls)
        self.assertFalse(self.kodi.builtins)
        self.assertFalse(self.home.getProperty('Starlight.Search.Recent'))

    def test_invalid_selection_window_and_control_rejected_before_actions(self):
        search = self.module('search')
        for args in ({'window': '-1'}, {'control': '0'}, {'window': '100000'},
                     {'control': '100000'}, {'source': 'movies'}, {'rows': 'top:510'}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                search.select(args)
        self.assertFalse(self.kodi.calls)
        self.assertFalse(self.kodi.builtins)

    def test_invalid_library_id_cannot_play(self):
        with self.assertRaises(ValueError):
            self.module('search').activate(self.record('Bad', kind='song', ident='-1'))
        self.assertFalse(self.kodi.builtins)
        self.assertFalse(self.kodi.calls)


class SearchPerformanceTests(RuntimeCase):
    def filters(self, method):
        return [call['params'].get('filter') for call in self.kodi.calls
                if call['method'] == method and call['params'].get('properties') != ['cast']]

    def test_later_words_never_narrow_the_library_filter(self):
        # Kodi compares raw text, so "miserables" in the filter would miss "Misérables".
        search = self.module('search')
        les = {'field': 'title', 'operator': 'contains', 'value': 'les'}
        self.kodi.responses['VideoLibrary.GetMovies'] = lambda p: {'result': {'movies': [
            {'movieid': 1, 'title': 'Les Misérables'}] if p.get('filter') == les else []}}
        rows = search.rank('les miserables', search.collect('les miserables', False, False)[0])
        self.assertEqual([row['title'] for row in rows['movies']], ['Les Misérables'])
        self.assertEqual(self.filters('VideoLibrary.GetMovies'), [les])
        self.assertEqual(self.filters('AudioLibrary.GetAlbums'), [dict(les, field='album')])

    def test_empty_libraries_get_no_rpc(self):
        for method in ('VideoLibrary.GetMovies', 'VideoLibrary.GetMovieSets', 'VideoLibrary.GetGenres'):
            self.kodi.responses[method] = {'result': {}}
        self.kodi.conditions -= {'Library.HasContent(music)', 'Library.HasContent(tvshows)'}
        records, errors = self.module('search').collect('dune', False, False)
        methods = {call['method'] for call in self.kodi.calls}
        self.assertEqual(methods, {'VideoLibrary.GetMovies', 'VideoLibrary.GetMovieSets', 'VideoLibrary.GetGenres'})
        self.assertFalse(errors)
        self.assertEqual([call['params']['type'] for call in self.kodi.calls
                          if call['method'] == 'VideoLibrary.GetGenres'], ['movie'])

    def test_first_pages_travel_in_one_batch_and_later_pages_follow(self):
        self.kodi.responses['VideoLibrary.GetMovies'] = lambda p: {'result': {'movies': [
            {'movieid': p['limits']['start'] + 1, 'title': 'Dune'}] if 'filter' in p and 'cast' not in p['properties'] else [],
            'limits': {'total': 2, 'start': p['limits']['start'], 'end': p['limits']['start'] + 1}}}
        records, errors = self.module('search').collect('dune', False, False)
        self.assertEqual(len(self.kodi.batches), 1)
        self.assertEqual(len(self.kodi.batches[0]), 10)
        self.assertEqual([r['id'] for r in records if r['type'] == 'movie'], ['1', '2'])

    def test_a_malformed_batch_reply_falls_back_to_single_calls(self):
        kodi = self.module('kodi')
        real = kodi.xbmc.executeJSONRPC

        def broken(payload):
            return '{"jsonrpc": "2.0"}' if payload.startswith('[') else real(payload)
        self.kodi.responses['VideoLibrary.GetMovies'] = {'result': {'movies': [{'movieid': 5, 'title': 'Dune'}]}}
        self.kodi.responses['AudioLibrary.GetSongs'] = {'error': {'code': -1}}
        with patch.object(kodi.xbmc, 'executeJSONRPC', broken):
            records, errors = self.module('search').collect('dune', False, False)
        self.assertIn('Dune', [record['title'] for record in records])
        self.assertIn('music', errors)
        self.assertNotIn('movies', errors)

    def test_cast_scans_need_two_letters_and_stop_after_the_page_cap(self):
        search = self.module('search')
        search.collect('d', False, False)
        self.assertFalse([call for call in self.kodi.calls if call['params'].get('properties') == ['cast']])
        self.kodi.calls.clear()
        self.kodi.responses['VideoLibrary.GetMovies'] = lambda p: {'result': {
            'movies': [{'movieid': 1, 'cast': [{'name': 'Dune Actor %d' % p['limits']['start']}]}],
            'limits': {'total': 10000, 'start': p['limits']['start'], 'end': p['limits']['start'] + 200}}}
        records, errors = search.collect('du', False, False)
        casts = [call for call in self.kodi.calls if call['method'] == 'VideoLibrary.GetMovies'
                 and call['params'].get('properties') == ['cast']]
        self.assertEqual(len(casts), search.ACTOR_PAGES)
        self.assertEqual(len([r for r in records if r['type'] == 'person']), search.ACTOR_PAGES)

    def test_final_response_completes_the_capped_people_scan(self):
        search = self.module('search')
        self.kodi.responses['VideoLibrary.GetMovies'] = lambda p: {'result': {
            'movies': [{'movieid': 1, 'cast': [{'name': 'Dune Actor %d' % p['limits']['start']}]}]
            if p.get('properties') == ['cast'] else [],
            'limits': {'total': 1000, 'start': p['limits']['start'], 'end': p['limits']['start'] + 200}}}
        staged = []
        original = self.home.setProperty

        def stage(name, value):
            original(name, value)
            if name.startswith('Starlight.Search.Response.'):
                staged.append(json.loads(value))
        self.home.setProperty = stage
        for query, first in (('du', search.ACTOR_PAGES), ('d', 0)):
            with self.subTest(query=query):
                staged.clear()
                self.home.setProperty('Starlight.Search.Request', '100.1')
                self.home.setProperty('Starlight.Search.Query', query)
                search.run({'request': '100.1', 'spotify': 'false'})
                self.assertEqual([response['done'] for response in staged], [False, True])
                self.assertEqual(staged[0]['counts']['people'], first)
                self.assertEqual(staged[-1]['counts']['people'], 5)

    def test_parallel_providers_keep_source_order(self):
        self.kodi.conditions.update({'System.HasAddon(plugin.audio.spotifykodiconnect)',
                                     'System.HasAddon(plugin.video.plexkodiconnect)'})
        routes = {'search_tracks': ('song', 'play_in_queue&track=%s&ms=1000&position=0&list=x'),
                  'search_albums': ('album', 'browse_album&albumid=%s'),
                  'search_artists': ('artist', 'browse_artist_everything&artistid=%s')}

        def response(params):
            directory = params['directory']
            if 'plexkodiconnect' in directory:
                return {'result': {'files': [{'title': 'Plex', 'type': 'movie',
                        'file': 'plugin://plugin.video.plexkodiconnect/starlight/item?rating_key=5'}]}}
            action = next(name for name in routes if name in directory)
            if action == 'search_tracks':
                time.sleep(.05)
            kind, route = routes[action]
            ident = {'song': 'A', 'album': 'B', 'artist': 'C'}[kind] * 22
            return {'result': {'files': [{'title': kind, 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=' + route % ident}]}}
        self.kodi.responses['Files.GetDirectory'] = response
        records, errors = self.module('search').collect_providers('x', True, True, lambda: True)
        self.assertFalse(errors)
        self.assertEqual([record['type'] for record in records], ['song', 'album', 'artist', 'movie'])

    def test_recent_query_skips_the_debounce_and_typed_query_waits(self):
        search = self.module('search')
        waits = []
        search.xbmc.Monitor = lambda: types.SimpleNamespace(waitForAbort=lambda delay: waits.append(delay) or False)
        self.home.setProperty('Starlight.Search.Recent', json.dumps(['dune']))
        self.home.setProperty('Starlight.Search.Request', '100.1')
        self.home.setProperty('Starlight.Search.Query', 'dune')
        search.run({'request': '100.1', 'spotify': 'false'})
        self.assertEqual(waits, [])
        self.home.setProperty('Starlight.Search.Query', 'dun')
        search.run({'request': '100.1', 'spotify': 'false'})
        self.assertEqual(waits, [.15])
        self.home.setProperty('Starlight.Search.Recent', 'not json')
        search.run({'request': '100.1', 'spotify': 'false'})
        self.assertEqual(waits, [.15, .15])

    def test_selection_opens_no_window_handle_for_the_target_window(self):
        self.kodi.responses['Player.Open'] = {'result': 'OK'}
        record = {'title': 'Dune song', 'type': 'song', 'source': 'library', 'id': '27'}
        self.kodi.labels['Container(614).ListItem.Property(Starlight.Search.Record)'] = json.dumps(record)
        self.home.setProperty('Starlight.Search.Query', 'dune')
        self.module('search').select({'window': '11100', 'control': '614'})
        self.assertEqual(set(self.kodi.windows), {10000})

    def test_ranking_matches_the_unfiltered_canonical_order(self):
        search = self.module('search')
        records = [{'title': 'Dune', 'type': 'person', 'source': 'library', 'id': 'Dune', 'art': {'thumb': 'b'}},
                   {'title': 'Dune', 'type': 'person', 'source': 'library', 'id': 'Dune', 'art': {'thumb': 'a'}},
                   {'title': 'Other', 'type': 'movie', 'source': 'library', 'id': '9'}]
        for values in (records, list(reversed(records))):
            rows = search.rank('dune', values)
            self.assertEqual([row['art']['thumb'] for row in rows['people']], ['a'])
            self.assertEqual(len(rows['top']), 1)

    def test_ascii_fast_path_matches_unicode_normalisation(self):
        kodi = self.module('kodi')
        import unicodedata
        for text in ('Star Wars: Episode IV', 'snake_case and-dash 42', 'ÉTOILE ﬁ Ångström', '', None, 7):
            slow = unicodedata.normalize('NFKD', str(text or '')).casefold()
            slow = ''.join(char for char in slow if not unicodedata.combining(char))
            self.assertEqual(kodi.words(text), kodi.WORD.findall(slow))


class ProviderContractTests(RuntimeCase):
    def test_real_spotify_artist_directory_route_resolves(self):
        self.kodi.conditions.update({'Player.HasAudio', 'System.HasAddon(plugin.audio.spotifykodiconnect)'})
        self.home.setProperty('Spotify.CurrentTrackId', '0123456789ABCDEFGHIJKL')
        self.kodi.labels['MusicPlayer.Artist'] = 'Tycho'
        self.kodi.responses['Files.GetDirectory'] = {'result': {'files': [{
            'label': 'Tycho', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_just_albums_and_singles&artistid=2222222222222222222222'}]}}
        self.module('actions').run('spotify.follow', {})
        self.assertEqual(self.kodi.builtins, ['RunPlugin(plugin://plugin.audio.spotifykodiconnect/?action=follow_artist&artistid=2222222222222222222222)'])

    def test_album_name_duplicates_require_user_selection(self):
        self.kodi.conditions.update({'Player.HasAudio', 'System.HasAddon(plugin.audio.spotifykodiconnect)'})
        self.home.setProperty('Spotify.CurrentTrackId', '0123456789ABCDEFGHIJKL')
        self.kodi.labels['MusicPlayer.Album'] = 'Awake'
        self.kodi.responses['Files.GetDirectory'] = {'result': {'files': [
            {'label': 'Awake', 'artist': ['Tycho'], 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_album&albumid=1111111111111111111111'},
            {'label': 'Awake', 'artist': ['Other'], 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_album&albumid=2222222222222222222222'}]}}
        self.module('actions').run('music.album', {})
        self.assertFalse(self.kodi.builtins)
        self.kodi.selection = 0
        self.module('actions').run('music.album', {})
        self.assertEqual(self.kodi.builtins, ['ActivateWindow(Music,"plugin://plugin.audio.spotifykodiconnect/?action=browse_album&albumid=1111111111111111111111",return)'])

    def test_search_song_replaces_the_old_music_queue(self):
        paths = ('http://127.0.0.1:52309/track/0123456789ABCDEFGHIJKL/283636ms.xwav',
                 'plugin://plugin.audio.spotifykodiconnect/?action=play_in_queue&'
                 'track=0123456789ABCDEFGHIJKL&ms=283636&position=4&list=action%3Dsearch_tracks')
        for path in paths:
            with self.subTest(path=path):
                self.kodi.playlists[0] = [('old-song.flac', None), ('old-next.flac', None)]
                self.kodi.playlists[1] = [('movie.mkv', None)]
                self.kodi.playlist_id, self.kodi.position = 0, 1
                search = self.module('search')
                record = search.provider_record({'file': path, 'title': 'Awake',
                    'artist': ['Tycho'], 'album': 'Awake', 'duration': 283,
                    'art': {'thumb': 'cover.jpg'}}, 'spotify', 'song')
                search.activate(record)
                queue = self.kodi.playlists[0]
                self.assertEqual([entry[0] for entry in queue], [record['path']])
                self.assertEqual((self.kodi.playlist_id, self.kodi.position), (0, 0))
                self.assertEqual(queue[0][1].info, {'title': 'Awake', 'artist': 'Tycho',
                    'album': 'Awake', 'duration': 283, 'mediatype': 'song'})
                self.assertEqual(queue[0][1].art, {'thumb': 'cover.jpg'})
                self.assertEqual(self.kodi.playlists[1], [('movie.mkv', None)])
                self.assertFalse(self.kodi.builtins)

    def test_search_relay_does_not_probe_the_python_stream(self):
        path = 'http://127.0.0.1:52309/track/0123456789ABCDEFGHIJKL/283636ms.xwav'
        search = self.module('search')
        record = search.provider_record({'file': path, 'title': 'Awake'}, 'spotify', 'song')
        search.activate(record)
        item = self.kodi.plays[0][1]
        self.assertEqual(item.mime_type, 'audio/x-wav')
        self.assertFalse(item.content_lookup)

    def test_invalid_search_playback_preserves_the_queue(self):
        self.kodi.playlists[0] = [('old-song.flac', None)]
        self.kodi.playlist_id, self.kodi.position = 0, 0
        search = self.module('search')
        with self.assertRaises(ValueError):
            search.activate({'path': 'http://example.com/song.wav', 'source': 'spotify',
                             'type': 'song', 'title': 'Invalid'})
        self.assertEqual(self.kodi.playlists[0], [('old-song.flac', None)])
        self.assertEqual((self.kodi.playlist_id, self.kodi.position), (0, 0))
        self.assertFalse(self.kodi.plays)

    def test_spotify_relay_song_identity_and_playback(self):
        path = 'http://127.0.0.1:52309/track/0123456789ABCDEFGHIJKL/283636ms.xwav'
        self.kodi.responses['Player.Open'] = {'result': 'OK'}
        search = self.module('search')
        record = search.provider_record({'file': path, 'title': 'Awake',
            'artist': ['Tycho'], 'album': 'Awake', 'duration': 283,
            'art': {'thumb': 'cover.jpg'}}, 'spotify', 'song')
        self.assertEqual(record['id'], '0123456789ABCDEFGHIJKL')
        search.activate(record)
        self.assertEqual(len(self.kodi.plays), 1)
        played_path, item = self.kodi.plays[0]
        self.assertEqual(played_path, path)
        self.assertEqual(item.info, {'title': 'Awake', 'artist': 'Tycho',
                                   'album': 'Awake', 'duration': 283,
                                   'mediatype': 'song'})
        self.assertEqual(item.art, {'thumb': 'cover.jpg'})
        for bad in (path.replace('127.0.0.1', 'example.com'), path.replace('52309', '80'),
                    path + '?other=1', path + '#fragment', path.replace('/track/', '/other/'),
                    path.replace('283636ms', '0ms'), path.replace('127.0.0.1', 'name@127.0.0.1')):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                search.provider_record({'file': bad, 'title': 'Awake'}, 'spotify', 'song')

    def test_plex_contract_search_and_item_action_stay_separate(self):
        self.kodi.conditions.add('System.HasAddon(plugin.video.plexkodiconnect)')
        def response(params):
            self.assertEqual(params['directory'], 'plugin://plugin.video.plexkodiconnect/starlight/search?query=dune')
            return {'result': {'files': [{'label': 'Dune', 'type': 'movie',
                'file': 'plugin://plugin.video.plexkodiconnect/starlight/item?rating_key=5d776824999c64001ec2d059'}]}}
        self.kodi.responses['Files.GetDirectory'] = response
        search = self.module('search')
        records, errors = search.collect_providers('dune', False, True, lambda: True)
        self.assertFalse(errors)
        rows = search.rank('dune', records)
        self.assertFalse(rows['top'])
        self.assertEqual(len(rows['plex']), 1)
        search.activate(rows['plex'][0])
        self.assertEqual(self.kodi.builtins, ['RunPlugin(plugin://plugin.video.plexkodiconnect/starlight/item?rating_key=5d776824999c64001ec2d059)'])

    def test_spotify_search_routes_and_artist_record(self):
        self.kodi.conditions.add('System.HasAddon(plugin.audio.spotifykodiconnect)')
        def response(params):
            directory = params['directory']
            if 'search_artists' in directory:
                return {'result': {'files': [{'label': 'Tycho', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_just_albums_and_singles&artistid=2222222222222222222222'}]}}
            return {'result': {'files': []}}
        self.kodi.responses['Files.GetDirectory'] = response
        records, errors = self.module('search').collect_providers('Tycho', True, False, lambda: True)
        self.assertFalse(errors)
        self.assertEqual(records[0]['id'], '2222222222222222222222')
        directories = [call['params']['directory'] for call in self.kodi.calls]
        self.assertIn('plugin://plugin.audio.spotifykodiconnect/?action=search_tracks&trackid=Tycho', directories)

    def test_provider_rejects_credentials_and_foreign_hosts(self):
        search = self.module('search')
        paths = ['plugin://evil/starlight/item?rating_key=abc',
                 'plugin://plugin.video.plexkodiconnect/starlight/item?rating_key=abc&X-Plex-Token=secret',
                 'plugin://plugin.video.plexkodiconnect/starlight/../../item?rating_key=abc']
        for path in paths:
            with self.assertRaises(ValueError):
                search.provider_record({'file': path, 'label': 'Dune'}, 'plex', 'movie')

    def test_staged_song_record_drives_native_selection(self):
        search = self.module('search')
        self.home.setProperty('Starlight.Search.Query', 'dune')
        self.home.setProperty('Starlight.Search.Request', '100.1')
        self.kodi.responses['AudioLibrary.GetSongs'] = {'result': {'songs': [
            {'songid': 5, 'title': 'Dune song', 'artist': ['Artist']}], 'limits': {'end': 1, 'total': 1}}}
        search.run({'request': '100.1'})
        response = json.loads(self.home.getProperty('Starlight.Search.Response.100.1'))
        record = response['rows']['music'][0]
        self.kodi.responses['Player.Open'] = {'result': 'OK'}
        self.kodi.labels['Container(511).ListItem.Property(Starlight.Search.Record)'] = json.dumps(record)
        search.select({'window': '11101', 'control': '511'})
        self.assertEqual(self.kodi.calls[-1]['method'], 'Player.Open')
        self.assertEqual(self.kodi.calls[-1]['params'], {'item': {'songid': 5}})
        self.assertEqual(self.home.getProperty('Starlight.Search.Recent'), '["dune"]')


class LikeProviderTests(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.kodi.conditions.add('Player.HasAudio')

    def test_youtube_music_track_toggles_through_ytm4k(self):
        self.kodi.conditions.add('System.HasAddon(plugin.audio.ytm4k)')
        self.home.setProperty('YTM4K.CurrentTrackId', 'dQw4w9WgXcQ')
        self.module('actions').run('music.like', {})
        self.assertEqual(self.kodi.builtins, ['NotifyAll(plugin.audio.ytm4k,Other.ToggleLike)'])

    def test_track_without_a_like_service_is_rejected(self):
        with self.assertRaises(ValueError):
            self.module('actions').run('music.like', {})
        self.assertFalse(self.kodi.builtins)

    def test_missing_provider_add_on_is_rejected(self):
        self.home.setProperty('YTM4K.CurrentTrackId', 'dQw4w9WgXcQ')
        with self.assertRaises(ValueError):
            self.module('actions').run('music.like', {})
        self.assertFalse(self.kodi.builtins)


class BoundaryTests(RuntimeCase):
    def test_command_specific_arguments_are_rejected(self):
        self.kodi.conditions.update({'Player.HasAudio', 'System.HasAddon(plugin.audio.spotifykodiconnect)'})
        self.home.setProperty('Spotify.CurrentTrackId', '0123456789ABCDEFGHIJKL')
        actions = self.module('actions')
        for command, args in [('music.like', {'artistid': '0123456789ABCDEFGHIJKL'}),
                              ('music.album', {'artistid': '0123456789ABCDEFGHIJKL'})]:
            with self.assertRaises(ValueError):
                actions.run(command, args)
        self.assertFalse(self.kodi.builtins)

    def test_spotify_song_route_requires_valid_queue_fields(self):
        search = self.module('search')
        for tail in ('', '&ms=bad&position=0&list=x', '&ms=1000&position=-1&list=x'):
            with self.assertRaises(ValueError):
                search.provider_record({'label': 'Song', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=play_in_queue&track=0123456789ABCDEFGHIJKL' + tail}, 'spotify', 'song')


class SearchResponseTests(RuntimeCase):
    def prepare(self, query='dune', request='100.1'):
        self.search = self.module('search')
        for method in ('VideoLibrary.GetMovies', 'VideoLibrary.GetTVShows',
                       'VideoLibrary.GetEpisodes', 'AudioLibrary.GetSongs',
                       'AudioLibrary.GetAlbums', 'AudioLibrary.GetArtists',
                       'VideoLibrary.GetMovieSets', 'VideoLibrary.GetGenres',
                       'AudioLibrary.GetGenres'):
            self.kodi.responses[method] = {'result': {}}
        self.home.setProperty('Starlight.Search.Query', query)
        self.home.setProperty('Starlight.Search.Request', request)
        self.home.setProperty('Starlight.Search.Busy', 'true')
        self.home.setProperty('Starlight.Search.Results', 'old results')
        self.home.setProperty('Starlight.Search.Errors', 'old errors')
        self.home.setProperty('Starlight.Search.Count.movies', '9')
        self.live = dict(self.home.props)
        self.stages = []
        original = self.home.setProperty
        def stage(name, value):
            original(name, value)
            if name.startswith('Starlight.Search.Response.'):
                self.stages.append((name, json.loads(value)))
            else:
                self.fail('Helper wrote live state: ' + name)
        self.home.setProperty = stage
        return self.search

    def response(self, request='100.1'):
        return json.loads(self.home.getProperty('Starlight.Search.Response.' + request))

    def assert_live_unchanged(self):
        self.assertEqual({key: value for key, value in self.home.props.items()
                          if not key.startswith('Starlight.Search.Response.')}, self.live)
        self.assertFalse(self.kodi.window(11101).controls)

    def test_stages_partial_then_terminal_without_live_state_or_control_writes(self):
        search = self.prepare()
        self.kodi.responses['VideoLibrary.GetMovies'] = {'result': {'movies': [
            {'movieid': 5, 'title': 'Dune'}]}}
        search.run({'request': '100.1', 'spotify': 'false', 'plex': 'false'})
        self.assertEqual([stage['done'] for name, stage in self.stages], [False, True])
        response = self.response()
        self.assertEqual(set(response), {'rows', 'counts', 'errors', 'done'})
        self.assertEqual(set(response['rows']), set(search.ROWS))
        self.assertEqual(set(response['counts']), set(search.ROWS))
        self.assertEqual(response['rows']['movies'][0]['title'], 'Dune')
        self.assertEqual(response['counts']['movies'], 1)
        self.assertEqual(response['errors'], [])
        self.assert_live_unchanged()

    def test_rows_are_limited_but_counts_include_all_ranked_matches(self):
        search = self.prepare()
        self.kodi.responses['VideoLibrary.GetMovies'] = lambda params: {'result': {
            'movies': [] if params['properties'] == ['cast'] else [
                {'movieid': number, 'title': 'Dune ' + str(number)} for number in range(1, 126)]}}
        search.run({'request': '100.1'})
        response = self.response()
        self.assertEqual((len(response['rows']['top']), len(response['rows']['movies'])), (20, 100))
        self.assertEqual((response['counts']['top'], response['counts']['movies']), (125, 125))
        self.assert_live_unchanged()

    def test_empty_query_stages_one_terminal_empty_response_without_queries(self):
        search = self.prepare(query='  ')
        search.run({'request': '100.1'})
        self.assertEqual(len(self.stages), 1)
        response = self.response()
        self.assertTrue(response['done'])
        self.assertTrue(all(rows == [] for rows in response['rows'].values()))
        self.assertTrue(all(count == 0 for count in response['counts'].values()))
        self.assertFalse(self.kodi.calls)
        self.assert_live_unchanged()

    def test_delayed_start_cannot_replace_newer_request_or_response(self):
        search = self.prepare(request='100.2')
        self.home.props['Starlight.Search.Response.100.2'] = 'newer response'
        search.run({'request': '100.1'})
        self.assertFalse(self.kodi.calls)
        self.assertFalse(self.stages)
        self.assertEqual(self.home.getProperty('Starlight.Search.Response.100.2'), 'newer response')
        self.assert_live_unchanged()

    def test_page_close_before_start_does_not_query_or_stage(self):
        search = self.prepare(request='')
        search.run({'request': '100.1'})
        self.assertFalse(self.kodi.calls)
        self.assertFalse(self.stages)
        self.assert_live_unchanged()

    def test_abort_during_debounce_clears_only_own_response(self):
        search = self.prepare()
        self.home.props['Starlight.Search.Response.100.1'] = 'old partial'
        self.home.props['Starlight.Search.Response.100.2'] = 'newer response'
        search.xbmc.Monitor = lambda: type('Monitor', (), {'waitForAbort': lambda monitor, delay: True})()
        search.run({'request': '100.1'})
        self.assertFalse(self.kodi.calls)
        self.assertFalse(self.home.getProperty('Starlight.Search.Response.100.1'))
        self.assertEqual(self.home.getProperty('Starlight.Search.Response.100.2'), 'newer response')
        self.assert_live_unchanged()

    def test_query_change_discards_old_worker_without_clearing_busy(self):
        search = self.prepare(query='old')
        def respond(params):
            self.home.props['Starlight.Search.Query'] = 'new query'
            return {'result': {'movies': [{'movieid': 1, 'title': 'Old'}]}}
        self.kodi.responses['VideoLibrary.GetMovies'] = respond
        search.run({'request': '100.1'})
        self.live['Starlight.Search.Query'] = 'new query'
        self.assertFalse(self.home.getProperty('Starlight.Search.Response.100.1'))
        self.assert_live_unchanged()

    def test_raw_query_spaces_remain_part_of_request_identity(self):
        search = self.prepare(query=' star ')
        def respond(params):
            self.assertEqual(params['filter']['value'], 'star')
            return {'result': {'movies': [{'movieid': 1, 'title': 'Star Wars'}]}}
        self.kodi.responses['VideoLibrary.GetMovies'] = respond
        search.run({'request': '100.1'})
        self.assertEqual(self.response()['rows']['movies'][0]['title'], 'Star Wars')
        self.assert_live_unchanged()

    def test_whitespace_only_query_change_cancels_old_worker(self):
        search = self.prepare(query='star ')
        def respond(params):
            self.home.props['Starlight.Search.Query'] = 'star'
            return {'result': {'movies': [{'movieid': 1, 'title': 'Star Wars'}]}}
        self.kodi.responses['VideoLibrary.GetMovies'] = respond
        search.run({'request': '100.1'})
        self.assertFalse(self.home.getProperty('Starlight.Search.Response.100.1'))
        self.live['Starlight.Search.Query'] = 'star'
        self.assert_live_unchanged()

    def test_late_stage_can_write_only_old_slot_and_cleanup_preserves_newer_slot(self):
        search = self.prepare()
        original = self.home.setProperty
        def supersede(name, value):
            if name == 'Starlight.Search.Response.100.1':
                self.home.props['Starlight.Search.Request'] = '100.2'
                self.home.props['Starlight.Search.Response.100.2'] = 'newer response'
            original(name, value)
        self.home.setProperty = supersede
        search.run({'request': '100.1'})
        self.live['Starlight.Search.Request'] = '100.2'
        self.assertFalse(self.home.getProperty('Starlight.Search.Response.100.1'))
        self.assertEqual(self.home.getProperty('Starlight.Search.Response.100.2'), 'newer response')
        self.assert_live_unchanged()

    def test_provider_failure_keeps_library_partial_then_stages_terminal_error(self):
        search = self.prepare()
        self.kodi.conditions.update({'System.HasAddon(plugin.audio.spotifykodiconnect)',
                                     'System.HasAddon(plugin.video.plexkodiconnect)'})
        self.kodi.responses['VideoLibrary.GetMovies'] = {'result': {'movies': [
            {'movieid': 5, 'title': 'Dune'}]}}
        def provider(params):
            self.assertFalse(self.stages[0][1]['done'])
            self.assertEqual(self.stages[0][1]['rows']['movies'][0]['title'], 'Dune')
            if 'plexkodiconnect' in params['directory']:
                return {'result': {'files': [{'title': 'Dune online', 'type': 'movie',
                    'file': 'plugin://plugin.video.plexkodiconnect/starlight/item?rating_key=5'}]}}
            return {'error': {'code': -1}}
        self.kodi.responses['Files.GetDirectory'] = provider
        search.run({'request': '100.1', 'spotify': 'true', 'plex': 'true'})
        response = self.response()
        self.assertTrue(response['done'])
        self.assertEqual(response['errors'], ['spotify'])
        self.assertEqual(response['rows']['plex'][0]['title'], 'Dune online')
        self.assertEqual(response['counts']['movies'], 1)
        self.assert_live_unchanged()

    def test_unexpected_worker_error_stages_terminal_helper_error_before_propagation(self):
        search = self.prepare()
        self.kodi.responses['VideoLibrary.GetMovies'] = {'result': []}
        with self.assertRaises(AttributeError):
            search.run({'request': '100.1'})
        response = self.response()
        self.assertTrue(response['done'])
        self.assertEqual(response['errors'], ['helper'])
        self.assert_live_unchanged()

    def test_oversized_current_query_stages_terminal_helper_error(self):
        search = self.prepare(query='d' * 257)
        with self.assertRaisesRegex(ValueError, 'at most 256'):
            search.run({'request': '100.1'})
        response = self.response()
        self.assertTrue(response['done'])
        self.assertEqual(response['errors'], ['helper'])
        self.assertFalse(self.kodi.calls)
        self.assert_live_unchanged()

    def test_stale_start_clears_only_own_existing_response_slot(self):
        search = self.prepare(request='100.2')
        self.home.props['Starlight.Search.Response.100.1'] = 'old partial'
        self.home.props['Starlight.Search.Response.100.2'] = 'newer response'
        search.run({'request': '100.1'})
        self.assertFalse(self.home.getProperty('Starlight.Search.Response.100.1'))
        self.assertEqual(self.home.getProperty('Starlight.Search.Response.100.2'), 'newer response')
        self.assertFalse(self.kodi.calls)
        self.assert_live_unchanged()

    def test_invalid_arguments_fail_before_any_side_effect(self):
        search = self.prepare()
        invalid = [{}, {'request': ''}, {'request': '100'}, {'request': '100.0'},
                   {'request': '100.01'}, {'request': '100.-1'}, {'request': '1.1\n'},
                   {'request': 'a.1'}, {'request': '1.' + '1' * 63},
                   {'request': None}, {'request': 10},
                   {'request': '100.1', 'spotify': 'TRUE'},
                   {'request': '100.1', 'plex': True},
                   {'request': '100.1', 'query': 'dune'},
                   {'request': '100.1', 'window': '11101'},
                   {'request': '100.1', 'control': '510'},
                   {'request': '100.1', 'source': 'movies'},
                   {'request': '100.1', 'rows': 'top:510'}]
        for args in invalid:
            with self.subTest(args=args), self.assertRaises(ValueError):
                search.run(args)
        self.assertFalse(self.kodi.calls)
        self.assertFalse(self.stages)
        self.assert_live_unchanged()


class SpotifyPageTests(RuntimeCase):
    def test_next_page_is_consumed_automatically_and_never_becomes_a_card(self):
        self.kodi.conditions.add('System.HasAddon(plugin.audio.spotifykodiconnect)')
        def response(params):
            path = params['directory']
            if 'search_artists' not in path:
                return {'result': {'files': []}}
            if 'offset=50' in path:
                return {'result': {'files': [{'title': 'Tycho', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_just_albums_and_singles&artistid=2222222222222222222222'}]}}
            return {'result': {'files': [
                {'title': 'Tycho tribute', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_just_albums_and_singles&artistid=1111111111111111111111'},
                {'label': 'Next page', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=search_artists&artistid=Tycho&offset=50&limit=50'}]}}
        self.kodi.responses['Files.GetDirectory'] = response
        records, errors = self.module('search').collect_providers('Tycho', True, False, lambda: True)
        self.assertFalse(errors)
        self.assertEqual([record['id'] for record in records], ['1111111111111111111111', '2222222222222222222222'])
        self.assertTrue(any('offset=50' in call['params']['directory'] for call in self.kodi.calls))


class MultiArtistTests(RuntimeCase):
    def test_collaboration_artist_choice_resolves_one_identity(self):
        self.kodi.conditions.update({'Player.HasAudio', 'System.HasAddon(plugin.audio.spotifykodiconnect)'})
        self.home.setProperty('Spotify.CurrentTrackId', '0123456789ABCDEFGHIJKL')
        self.kodi.labels['MusicPlayer.Artist'] = 'Tycho / Bonobo'
        self.kodi.selection = 0
        def response(params):
            self.assertEqual(params['directory'], 'plugin://plugin.audio.spotifykodiconnect/?action=search_artists&artistid=Tycho')
            return {'result': {'files': [{'title': 'Tycho', 'file': 'plugin://plugin.audio.spotifykodiconnect/?action=browse_artist_just_albums_and_singles&artistid=2222222222222222222222'}]}}
        self.kodi.responses['Files.GetDirectory'] = response
        self.module('actions').run('spotify.follow', {})
        self.assertEqual(self.kodi.builtins, ['RunPlugin(plugin://plugin.audio.spotifykodiconnect/?action=follow_artist&artistid=2222222222222222222222)'])


class NativeInfoTests(RuntimeCase):
    def test_native_info_receives_full_metadata_and_playback_identity(self):
        self.kodi.responses['VideoLibrary.GetMovieDetails'] = {'result': {'moviedetails': {
            'movieid': 7, 'title': 'Dune', 'file': '/library/dune.mkv', 'plot': 'A desert world.',
            'year': 2021, 'runtime': 9300, 'playcount': 0, 'genre': ['Science Fiction'],
            'art': {'poster': 'poster.jpg'}, 'cast': [{'name': 'Actor', 'role': 'Paul', 'order': 0}],
            'resume': {'position': 120, 'total': 9300}}}}
        search = self.module('search')
        search.activate({'id': '7', 'type': 'movie', 'source': 'library', 'title': 'Dune'})
        self.assertEqual(self.kodi.calls[-1]['method'], 'VideoLibrary.GetMovieDetails')
        item = self.kodi.infos[0]
        self.assertEqual(item.info['dbid'], 7)
        self.assertEqual(item.info['plot'], 'A desert world.')
        self.assertEqual(item.info['filenameandpath'], '/library/dune.mkv')
        self.assertEqual(item.info['resume'], (120, 9300))
        self.assertEqual(item.art['poster'], 'poster.jpg')
        self.assertEqual(item.info['cast'][0].name, 'Actor')


class EntryTests(RuntimeCase):
    def test_unknown_command_and_duplicate_arguments_fail(self):
        default = importlib.import_module('default')
        with self.assertRaises(ValueError):
            default.dispatch(['unknown'])
        with self.assertRaises(ValueError):
            default.dispatch(['search', 'query=a', 'query=b'])
        self.assertFalse(self.kodi.builtins)
