"""Failure inventory for the Starlight configuration model, written before runtime code.

Full list: /home/user/task-scratch/starlight-remediation-20261026/config-remediation/failure-inventory.md.
Second review: /home/user/task-scratch/starlight-remediation-20261026/config-review2-remediation/failure-inventory.md.
Manifest: a registry call to the skin plugin; a v1 or damaged manifest accepted; a bad manifest that
writes or clears the projection; an adapter shown while the required add-on is disabled or removed;
unchanged repair that writes or reloads; a stored native Board projected unsupported.
Identity: native Live TV and Radio pages, native music pages, or a custom hub kept over the page in view.
Editors: Hide or Show that reverses the chosen action; icon names without art; validation text lost.
Reload: a pending Home reload queued after a successful window or path navigation.
Writes: unquoted quotes, backslashes, commas, parentheses, Unicode, and literal INFO or
LOCALIZE text in Skin.SetString; Skin.SetStrings used instead of stock Skin.SetString/Skin.Reset;
atomic file write failure damaging home.json or leaving temp files; interrupted projection leaving
Applied set; wrong skin changing settings; a write that reads back different; unchanged repair
calling builtins.
Documents: empty, invalid UTF-8, not JSON, wrong version, boolean or negative revision, duplicate ids,
unknown keys, bad icons, bad actions, bad sources, executable or traversal paths.
Commit: lock held by another process; lock held during dialog input; edit from stale
state; two stable-id edits; removed target; failure before projection; interrupted old
state with Applied empty; stale tail keys; capacity file missing or invalid; no write
after cancel.
Model: hide and show lose submenus; enabled count above the slot limit; disabled entries
dropped; unavailable adapter or registry failure blocks edits or hides a slot; defaults
ignore old layout choices; old keys survive a successful commit; defaults replace
malformed data without consent; an unsupported Board is dropped or blocks unrelated edits;
a new incompatible Board passes after the layout dialog raced a source change.
Open: slot to stable id mismatch; removed target; user text in a builtin; free-form
builtin actions; Back in the hub menu runs an action; the menu loses icons or the Open
entry; a chosen submenu id is not retested after the dialog; custom hub identity set for
a canceled menu; focus overwrites a valid custom hub or resolves a fixed page.
Chooser: cancel at each stage writes; provider error leaves the level; Back skips a
level; folder label lost; media target lost; favourite command string executed; script,
app, and unknown favourites accepted; adapters offered without Board support.
Pins: file turned into a directory source; media without a validated identity; folder
pinned with unknown media; no hub for a shortcut; context item shown for paths the
helper rejects or hidden for a typed library item backed by a filesystem URL.
Dispatch: eager import of the config modules; unknown, removed, or extra arguments.
Reload: an eager ReloadSkin inside commit or repair; more than one refresh per command;
any refresh outside Home; a refresh before dialogs and locks end.
Damage: a prompt from automatic repair or editor entry; a repeated prompt after a declined
reset; reset without the exact raw value; Rejected lost.
Performance: a GUI round trip for every skin write; a readback before the closing barrier;
an unchanged repair that reads home.json, takes the lock or scans skin strings; a skipped
repair after home.json, the manifest, Applied, Status or a required add-on changed; a
cached damaged result after a fix; a locked read for a healthy hub; an icon listing for
an edit without icons; repeated manifest parses; repeated window checks in one lookup.
"""
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest

from fakes import Kodi

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

STRINGS = {0: 'Programs', 31012: 'Recently added movies', 31014: 'Recently added episodes', 31003: 'Movies', 31004: 'TV shows', 31005: 'Music', 31006: 'Discover',
           31665: 'Live TV', 31011: 'Continue watching', 31013: 'Next up', 31438: 'Episodes', 31900: 'Trending',
           31901: 'Popular'}
ICONS = ('discover', 'home', 'livetv', 'more', 'movies', 'music', 'search', 'settings', 'tv')
PKC = 'plugin.video.plexkodiconnect'
PVR_WINDOWS = ('tvchannels', 'tvguide', 'tvrecordings', 'tvtimers', 'tvtimerrules', 'tvsearch',
               'radiochannels', 'radioguide', 'radiorecordings', 'radiotimers', 'radiotimerrules', 'radiosearch')


def adapter(ident, label, prefix=0, requires='', target='videos', parts=False):
    """One manifest adapter with the exact v2 fields."""
    base = 'plugin://skin.starlight/?source=' + ident
    return {'id': ident, 'label': label, 'label_prefix': prefix, 'requires': requires, 'target': target,
            'path': base + '&part=row', 'feature': base + '&part=feature' if parts else '',
            'tiles': base + '&part=tiles' if parts else ''}


def default_adapters():
    return [adapter('continue', 31011, parts=True), adapter('movies', 31012), adapter('next', 31013),
            adapter('episodes', 31014),
            adapter('discovertrending', 31900, 31006, PKC, parts=True), adapter('discoverpopular', 31901, 31006, PKC)]


def trim_param(value):
    """Port of the parameter trimming in Kodi's CUtil::SplitParams."""
    if len(value) > 1 and value[0] == '"' and value[-1] == '"':
        return value[1:-1]
    if len(value) > 3 and value[-1] == '"':
        quote = value.find('"')
        if 1 < quote < len(value) - 1 and value[quote - 1] == '=':
            return value[:quote] + value[quote + 1:-1]
    return value


def split_exec(command):
    """Port of CUtil::SplitParams and SplitExecFunction (Util.cpp, ExecString.cpp)."""
    start, end = command.find('('), command.rfind(')')
    function = command[:start].strip().lower()
    text = command[start + 1:end]
    params, quoted, last_escaped, depth, white, value = [], False, False, 0, 0, ''
    for pos, char in enumerate(text):
        escaped = pos > 0 and text[pos - 1] == '\\' and not last_escaped
        last_escaped = escaped
        if quoted:
            if char == '"' and not escaped:
                quoted = False
        else:
            if char == '"' and not escaped:
                quoted = True
            if depth and char == ')':
                depth -= 1
            if char == '(':
                depth += 1
            if not depth and char == ',':
                params.append(trim_param(value[:white] if white else value))
                value, white = '', 0
                continue
        if char in '"\\' and escaped:
            value = value[:-1] + char
            continue
        if char == ' ' and not quoted:
            if not value:
                continue
            white = white or len(value)
        else:
            white = 0
        value += char
    if depth or quoted:
        raise AssertionError('unbalanced builtin: ' + command)
    value = value[:white] if white else value
    value = trim_param(value)
    if value or params:
        params.append(value)
    return function, params


class Script:
    """Scripted native dialogs. An answer is an index or a label; an empty queue cancels."""

    def __init__(self):
        self.queue = {'select': [], 'input': [], 'yesno': []}
        self.seen, self.notices, self.on_input, self.defaults = [], [], None, []
        self.menus, self.asked = [], []

    def answer(self, kind, *values):
        self.queue[kind].extend(values)

    def select(self, heading, items, *args, **kwargs):
        labels = [getattr(item, 'label', item) for item in items]
        self.seen.append((heading, labels))
        self.menus.append((heading, list(items), kwargs))
        if not self.queue['select']:
            return -1
        value = self.queue['select'].pop(0)
        if isinstance(value, str):
            if value not in labels:
                raise AssertionError('%r not in %r (%s)' % (value, labels, heading))
            return labels.index(value)
        return value

    def input(self, heading, defaultt='', *args, **kwargs):
        self.defaults.append(defaultt)
        if self.on_input:
            self.on_input()
        return self.queue['input'].pop(0) if self.queue['input'] else ''

    def yesno(self, *args, **kwargs):
        self.asked.append(args)
        return self.queue['yesno'].pop(0) if self.queue['yesno'] else False

    def notification(self, heading, message, *args, **kwargs):
        self.notices.append(message)

    def headings(self):
        return [heading for heading, items in self.seen]


class World:
    """Kodi fakes with a Skin.String store driven by a faithful builtin parser."""

    def __init__(self, case):
        self.kodi = Kodi().install()
        self.tmp = Path(tempfile.mkdtemp())
        case.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / 'temp').mkdir()
        (self.tmp / 'profile' / 'addon_data' / 'script.starlight').mkdir(parents=True)
        (self.tmp / 'skin' / 'resources').mkdir(parents=True)
        (self.tmp / 'skin' / 'media' / 'icons').mkdir(parents=True)
        for name in ICONS:
            (self.tmp / 'skin' / 'media' / 'icons' / (name + '.png')).write_bytes(b'')
        (self.tmp / 'skin' / 'media' / 'icons' / 'readme.txt').write_bytes(b'')
        self.hub_slots, self.widget_slots, self.adapters = 10, 18, default_adapters()
        self.write_manifest()
        self.strings, self.calls, self.count = {}, [], 0
        # Posted (wait=False) skin writes stay queued until a waited write, like Kodi's FIFO messenger.
        self.posted, self.waits = [], []
        self.fail_at, self.drop, self.mangle = None, set(), set()
        self.dialog, self.directories, self.listitem = Script(), {}, None
        xbmc, gui = sys.modules['xbmc'], sys.modules['xbmcgui']
        xbmc.executebuiltin = self.builtin
        xbmc.getInfoLabel = self.info
        xbmc.getLocalizedString = lambda number: STRINGS.get(number, '')
        self.skin_id = 'skin.starlight'
        xbmc.getSkinDir = lambda: self.skin_id
        gui.Dialog = lambda: self.dialog
        gui.INPUT_ALPHANUM = 0
        vfs = types.ModuleType('xbmcvfs')
        vfs.translatePath = self.translate
        vfs.listdir = lambda path: ([], sorted(os.listdir(path)))
        sys.modules['xbmcvfs'] = vfs
        self.kodi.conditions.update({'Window.IsActive(home)', 'System.AddonIsEnabled(%s)' % PKC})
        self.kodi.responses.update({
            'Files.GetDirectory': self.get_directory,
            'GUI.ActivateWindow': {'result': 'OK'}, 'Player.Open': {'result': 'OK'},
            'Addons.ExecuteAddon': {'result': 'OK'},
        })

    def translate(self, path):
        for prefix, folder in (('special://skin/', 'skin'), ('special://temp/', 'temp'),
                               ('special://profile/', 'profile')):
            if path.startswith(prefix):
                return str(self.tmp / folder / path[len(prefix):])
        raise AssertionError('unexpected path ' + path)

    def config_file(self):
        return self.tmp / 'profile' / 'addon_data' / 'script.starlight' / 'home.json'

    def rejected_file(self):
        return self.tmp / 'profile' / 'addon_data' / 'script.starlight' / 'home.json.rejected'

    def raw(self):
        path = self.config_file()
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def write_raw(self, content):
        path = self.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding='utf-8')

    def rejected(self):
        path = self.rejected_file()
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def capacity(self, value):
        """Write the raw manifest text, valid or not."""
        text = value if isinstance(value, str) else json.dumps(value)
        (self.tmp / 'skin' / 'resources' / 'configuration.json').write_text(text)

    def write_manifest(self, adapters=None):
        if adapters is not None:
            self.adapters = adapters
        self.capacity({'v': 2, 'hub_slots': self.hub_slots, 'widget_slots': self.widget_slots,
                       'adapters': self.adapters})

    def slots(self, hubs, widgets):
        self.hub_slots, self.widget_slots = hubs, widgets
        self.write_manifest()

    def set_adapters(self, adapters=None):
        self.write_manifest(default_adapters() if adapters is None else adapters)

    def extra_adapter(self, ident, **fields):
        """The default manifest plus one changed adapter."""
        return [dict(item, **fields) if item['id'] == ident else item for item in default_adapters()]

    def info(self, name):
        match = re.fullmatch(r'Skin\.String\((.+)\)', name)
        return self.strings.get(match.group(1).lower(), '') if match else self.kodi.labels.get(name, '')

    def builtin(self, command, wait=False):
        self.count += 1
        if self.fail_at == self.count:
            # Kodi still runs the writes the dead process already posted.
            self.flush_posted()
            raise RuntimeError('simulated process failure')
        self.calls.append(command)
        self.waits.append(wait)
        function, params = split_exec(command)
        if function == 'skin.setstrings':
            raise AssertionError('Custom Skin.SetStrings batch builtin is removed: ' + command)
        if function in ('skin.setstring', 'skin.reset'):
            if wait not in (True, False):
                raise AssertionError('Skin writes pass an explicit wait flag')
            self.posted.append((function, params))
            if wait:
                self.flush_posted()

    def flush_posted(self):
        posted, self.posted = self.posted, []
        for function, params in posted:
            self.apply(function, params)

    def apply(self, function, params):
        if function == 'skin.setstring':
            if len(params) != 2:
                raise AssertionError('Skin.SetString takes name and value')
            key = params[0].lower()
            if key in self.drop:
                return
            self.strings[key] = params[1] + ('x' if key in self.mangle else '')
        else:
            if len(params) != 1:
                raise AssertionError('Skin.Reset takes one name')
            key = params[0].lower()
            if key in self.drop:
                return
            self.strings.pop(key, None)

    def skin(self, name):
        return self.strings.get(name.lower(), '')

    def doc(self):
        return json.loads(self.raw())

    def put(self, name, value):
        self.strings[name.lower()] = value

    def get_directory(self, params):
        rows = self.directories.get(params['directory'])
        if rows is None or rows == 'error':
            return {'error': {'code': -32000, 'message': 'private ' + params['directory']}}
        return {'result': {'files': rows}}

    def calls_to(self, method):
        return [call['params'] for call in self.kodi.calls if call['method'] == method]


class ConfigCase(unittest.TestCase):
    def setUp(self):
        self.world = World(self)
        for name in list(sys.modules):
            # Drop the packages too: a stale submodule attribute would bypass sys.modules.
            if name == 'resources' or name.startswith('resources.') or name == 'default':
                del sys.modules[name]
        self.config = importlib.import_module('resources.lib.config')
        self.config.LOCK_TIMEOUT = 0.2

    @property
    def w(self):
        return self.world

    def ui(self):
        return importlib.import_module('resources.lib.config_ui')

    def repair_home(self):
        """The first repair that Home starts, with the pending refresh already flushed."""
        self.config.repair()
        self.config.flush()
        self.w.calls.clear()

    def repaired(self):
        self.config.repair()
        return self.w.doc()

    def hub(self, doc, ident):
        return next(hub for hub in doc['hubs'] if hub['id'] == ident)


class ModelTests(ConfigCase):
    def test_empty_document_creates_defaults_and_derived_keys(self):
        self.assertEqual(self.config.repair(), 'ok')
        doc = self.w.doc()
        self.assertEqual([hub['id'] for hub in doc['hubs']], ['movies', 'tv', 'music', 'discover', 'livetv'])
        self.assertEqual([w['id'] for w in doc['widgets']], ['continue', 'movies', 'next', 'episodes', 'livetv'])
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), str(doc['rev']))
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Movies')
        self.assertEqual(self.w.skin('Hub.4.Label'), 'Discover')
        self.assertEqual(self.w.skin('Hub.1.Icon'), 'movies')
        self.assertEqual(self.w.skin('Hub.6.Id'), '')
        self.assertEqual(self.w.skin('Home.Widget.1.Id'), 'continue')
        self.assertEqual(self.w.skin('Home.Widget.1.Title'), 'Continue watching')
        self.assertEqual(self.w.skin('Home.Widget.1.Layout'), 'board')
        self.assertEqual(self.w.skin('Home.Widget.1.BoardMode'), 'adapter')
        self.assertTrue(self.w.skin('Home.Widget.1.FeaturePath').endswith('part=feature'))
        self.assertTrue(self.w.skin('Home.Widget.1.TilesPath').endswith('part=tiles'))
        self.assertEqual(self.w.skin('Home.Widget.2.Shape'), 'poster')
        self.assertEqual(self.w.skin('Home.Widget.3.Shape'), 'landscape')
        self.assertEqual(self.w.skin('Home.Widget.5.Target'), 'tvchannels')
        self.assertEqual(self.w.skin('Home.Widget.6.Id'), '')

    def test_document_is_compact_ascii_and_native_widgets_derive_paths(self):
        self.config.repair()
        path = 'videodb://movies/sets/'

        def edit(doc):
            doc['widgets'][1]['source'] = {'kind': 'native', 'path': path, 'media': 'video'}
            doc['widgets'][1]['title'] = 'Français "x"'
        self.config.commit(edit)
        raw = self.w.raw()
        self.assertTrue(raw.isascii())
        self.assertNotIn(', ', raw)
        self.assertNotIn(': ', raw)
        self.assertEqual(self.w.skin('Starlight.Config'), '')
        self.assertEqual(self.w.skin('Home.Widget.2.Path'), path)
        self.assertEqual(self.w.skin('Home.Widget.2.Target'), 'videos')
        self.assertEqual(self.w.skin('Home.Widget.2.BoardMode'), 'native')
        self.assertEqual(self.w.skin('Home.Widget.2.FeaturePath'), '')
        self.assertEqual(self.w.skin('Home.Widget.2.Title'), 'Français "x"')

    def test_values_survive_the_native_builtin_parser(self):
        self.config.repair()
        awkward = ['He said "hi"', 'back\\slash\\', 'a, b (c) d', '  spaced  out ', 'Café 中文',
                   '$INFO[Player.Title]', '$LOCALIZE[31003]', 'ends with quote"', '\\"', '="x"']
        for number, value in enumerate(awkward):
            def edit(doc, value=value):
                doc['hubs'][0]['label'] = value.strip()
            self.config.commit(edit)
            expected = value.strip()
            self.assertEqual(self.w.skin('Hub.1.Label'), expected)
            self.assertEqual(self.w.doc()['hubs'][0]['label'], expected)

    def test_stock_builtins_clear_applied_first_and_set_applied_last(self):
        self.w.put('Home.Movies.Layout', 'poster')
        self.config.repair()
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'ready')
        self.assertEqual(self.w.skin('Home.Movies.Layout'), '')
        self.assertEqual(self.w.skin('Starlight.Config'), '')
        self.assertTrue(all(call.startswith(('Skin.SetString(', 'Skin.Reset(')) for call in self.w.calls))
        self.assertTrue(self.w.calls[-1].startswith('Skin.SetString("Starlight.Config.Applied",'))
        self.w.calls.clear()
        self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        self.assertEqual(self.w.calls[0], 'Skin.Reset("Starlight.Config.Applied")')
        self.assertEqual(self.w.calls[1], 'Skin.SetString("Hub.1.Label","Films")')
        self.assertEqual(self.w.calls[2], 'Skin.SetString("Starlight.Config.Applied","2")')
        self.assertEqual(len(self.w.calls), 3)

    def test_atomic_file_write_failure_keeps_old_file_and_writes_no_skin_strings(self):
        self.config.repair()
        before_raw = self.w.raw()
        before_strings = dict(self.w.strings)
        self.w.calls.clear()
        real_replace = os.replace

        def fail_replace(src, dst):
            raise OSError('disk full')
        os.replace = fail_replace
        try:
            with self.assertRaises(self.config.ConfigError):
                self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        finally:
            os.replace = real_replace
        self.assertEqual(self.w.raw(), before_raw)
        self.assertEqual(self.w.strings, before_strings)
        self.assertEqual(self.w.calls, [])
        leftovers = list(self.w.config_file().parent.glob('*.tmp'))
        self.assertEqual(leftovers, [])

    def test_wrong_skin_is_rejected_before_any_file_or_skin_write(self):
        self.config.repair()
        before_raw = self.w.raw()
        before_strings = dict(self.w.strings)
        self.w.calls.clear()
        self.w.skin_id = 'skin.arctic.fuse.3'
        for call in (self.config.repair, lambda: self.config.commit(lambda doc: doc['hubs'][0].update(label='Films')),
                     lambda: self.config.reset(before_raw)):
            with self.assertRaises(self.config.ConfigError):
                call()
        self.assertEqual(self.w.raw(), before_raw)
        self.assertEqual(self.w.strings, before_strings)
        self.assertEqual(self.w.calls, [])

    def test_mismatched_readback_fails_and_a_repair_heals(self):
        self.config.repair()
        self.w.mangle.add('hub.1.label')
        with self.assertRaises(self.config.ConfigError):
            self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        self.w.mangle.clear()
        self.config.repair()
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')

    def test_dropped_write_fails(self):
        self.config.repair()
        self.w.drop.add('hub.1.label')
        with self.assertRaises(self.config.ConfigError):
            self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))

    def test_malformed_documents_are_rejected_and_preserved(self):
        good = self.config.default_config()
        cases = ['not json', '[]', '{}', '', b'\xff\xfe\x00broken',
                 json.dumps(dict(good, v=2)), json.dumps(dict(good, rev=True)),
                 json.dumps(dict(good, rev=-1)), json.dumps(dict(good, extra=1)),
                 json.dumps(dict(good, hubs=good['hubs'] + good['hubs'])),
                 json.dumps(dict(good, hubs=[dict(good['hubs'][0], icon='../x')])),
                 json.dumps(dict(good, hubs=[dict(good['hubs'][0], action={'t': 'builtin', 'c': 'Quit()'})])),
                 json.dumps(dict(good, hubs=[dict(good['hubs'][0], enabled='yes')])),
                 json.dumps(dict(good, widgets=[dict(good['widgets'][0], layout='grid')])),
                 json.dumps(dict(good, widgets=[dict(good['widgets'][0], shape='circle')])),
                 json.dumps(dict(good, widgets=[dict(good['widgets'][0], source={'kind': 'native', 'path': 'script://x', 'media': 'video'})]))]
        for raw in cases:
            self.w.strings.clear()
            self.w.write_raw(raw)
            self.w.put('Starlight.Config.Applied', '3')
            self.w.put('Starlight.Config.Status', 'ready')
            self.w.calls.clear()
            self.assertEqual(self.config.repair(), 'damaged', repr(raw))
            expected_bytes = raw if isinstance(raw, bytes) else raw.encode('utf-8')
            self.assertEqual(self.w.config_file().read_bytes(), expected_bytes)
            self.assertEqual(self.w.skin('Starlight.Config.Applied'), '')
            self.assertEqual(self.w.skin('Starlight.Config.Status'), 'damaged')
            self.assertEqual(len(self.w.calls), 2)
            with self.assertRaises(self.config.ConfigError):
                self.config.commit(lambda doc: None)
            self.assertEqual(self.w.config_file().read_bytes(), expected_bytes)

    def test_reset_requires_the_exact_raw_text_and_copies_bytes_to_rejected(self):
        self.w.write_raw(b'\xffbroken')
        self.assertEqual(self.config.repair(), 'damaged')
        raw_first = self.config.read_raw()
        self.w.write_raw('broken again')
        with self.assertRaises(self.config.ConfigError):
            self.config.reset(raw_first)
        self.assertEqual(self.w.raw(), 'broken again')
        self.config.reset('broken again')
        self.assertEqual(self.w.rejected(), 'broken again')
        self.assertEqual(len(self.w.doc()['hubs']), 5)
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'ready')
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), str(self.w.doc()['rev']))
        # Binary-corrupt file also survives reset cleanly into home.json.rejected.
        self.w.write_raw(b'\xff\xfeinvalid')
        self.assertEqual(self.config.repair(), 'damaged')
        self.config.reset(self.config.read_raw())
        self.assertEqual(self.w.rejected_file().read_bytes(), b'\xff\xfeinvalid')
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'ready')

    def test_automatic_repair_keeps_the_damaged_file_and_never_resets(self):
        self.w.write_raw('broken')
        self.w.calls.clear()
        for attempt in range(3):
            self.assertEqual(self.config.repair(), 'damaged')
        self.assertEqual(self.w.raw(), 'broken')
        self.assertEqual(len(self.w.calls), 1)

    def test_capacity_file_is_required(self):
        good = {'v': 2, 'hub_slots': 10, 'widget_slots': 18, 'adapters': []}
        for value in (None, 'nope', dict(good, v=1), dict(good, v=3), dict(good, hub_slots=0), dict(good, widget_slots=100),
                      dict(good, hub_slots=True), {key: good[key] for key in ('v', 'hub_slots', 'widget_slots')},
                      {'v': 1, 'hub_slots': 10, 'widget_slots': 18}):
            path = self.w.tmp / 'skin' / 'resources' / 'configuration.json'
            if value is None:
                path.unlink()
            else:
                self.w.capacity(value)
            with self.assertRaises(self.config.ConfigError):
                self.config.repair()
            with self.assertRaises(self.config.ConfigError):
                self.config.commit(lambda doc: None)
            self.assertEqual(self.w.calls, [])

    def test_enabled_entries_count_against_slots_and_hidden_entries_keep_data(self):
        self.w.slots(2, 3)
        self.config.repair()
        doc = self.w.doc()
        self.assertEqual(len(doc['hubs']), 5)
        self.assertEqual(self.w.skin('Hub.2.Id'), 'tv')
        self.assertEqual(self.w.skin('Hub.3.Id'), '')
        self.assertEqual(self.w.skin('Home.Widget.3.Id'), 'next')
        self.assertEqual(self.w.skin('Home.Widget.4.Id'), '')

        def hide(doc):
            doc['hubs'][0]['enabled'] = False
        self.config.commit(hide)
        self.assertEqual(self.w.skin('Hub.1.Id'), 'tv')
        self.assertEqual(self.w.skin('Hub.2.Id'), 'music')
        self.assertEqual(len(self.w.doc()['hubs']), 5)
        self.assertEqual([hub['id'] for hub in self.config.shown(self.w.doc()['hubs'], 2)], ['tv', 'music'])
        with self.assertRaises(ValueError):
            self.ui().run('config.open', {'slot': '3'})

    def test_hide_and_show_keep_submenu_and_id(self):
        self.config.repair()

        def add(doc):
            self.hub(doc, 'music')['subs'].append(
                {'id': 'a1', 'label': 'Albums', 'icon': 'music',
                 'action': {'t': 'path', 'w': 'music', 'p': 'musicdb://albums/'}})
        self.config.commit(add)
        self.config.commit(lambda doc: self.hub(doc, 'music').update(enabled=False))
        self.assertEqual(self.w.skin('Hub.3.Id'), 'discover')
        self.config.commit(lambda doc: self.hub(doc, 'music').update(enabled=True))
        music = self.hub(self.w.doc(), 'music')
        self.assertEqual(music['subs'][0]['id'], 'a1')

    def test_unavailable_adapter_projects_a_slot_state_and_keeps_unrelated_edits(self):
        self.config.repair()
        before = self.w.doc()['widgets']
        self.w.set_adapters([adapter('continue', 31011, parts=True)])
        self.config.commit(lambda doc: self.hub(doc, 'movies').update(label='Films'))
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')
        self.assertEqual(self.w.doc()['widgets'], before)
        self.assertEqual(self.w.skin('Home.Widget.1.State'), 'ready')
        for number in (2, 3, 4):
            self.assertEqual(self.w.skin('Home.Widget.%d.State' % number), 'unavailable')
            for name in ('Path', 'Target', 'FeaturePath', 'TilesPath', 'BoardMode'):
                self.assertEqual(self.w.skin('Home.Widget.%d.%s' % (number, name)), '')
        self.assertEqual(self.w.skin('Home.Widget.2.Id'), 'movies')
        self.assertEqual(self.w.skin('Home.Widget.2.Layout'), 'row')
        self.assertEqual(self.w.skin('Home.Widget.5.State'), 'ready')
        self.w.set_adapters()
        self.config.repair()
        self.assertEqual(self.w.skin('Home.Widget.2.State'), 'ready')
        self.assertTrue(self.w.skin('Home.Widget.2.Path'))

    def test_registry_is_the_skin_manifest_and_never_a_plugin_call(self):
        self.assertEqual(self.config.repair(), 'ok')
        self.assertEqual(self.w.calls_to('Files.GetDirectory'), [])
        self.assertFalse(hasattr(self.config, 'ADAPTERS'))
        self.assertFalse(hasattr(self.config, 'available_adapters'))
        adapters = self.config.registry()
        self.assertEqual(sorted(adapters), ['continue', 'discoverpopular', 'discovertrending', 'episodes', 'movies', 'next'])
        self.assertEqual(adapters['continue']['label'], 'Continue watching')
        self.assertEqual(adapters['discovertrending']['label'], 'Discover \u00b7 Trending')
        self.assertEqual(adapters['movies']['path'], 'plugin://skin.starlight/?source=movies&part=row')
        self.assertEqual((adapters['movies']['feature'], adapters['movies']['tiles']), ('', ''))
        self.assertEqual(self.w.skin('Home.Widget.1.State'), 'ready')

    def test_bad_manifest_raises_a_useful_error_and_keeps_the_projection(self):
        self.config.repair()
        self.config.flush()
        self.w.calls.clear()
        keep = dict(self.w.strings)
        trending = default_adapters()[4]
        bad = {
            'unknown field': dict(trending, extra=1),
            'missing field': {key: value for key, value in trending.items() if key != 'tiles'},
            'string label': dict(trending, label='31900'),
            'zero label': dict(trending, label=0),
            'boolean label': dict(trending, label=True),
            'negative prefix': dict(trending, label_prefix=-1),
            'bad requirement': dict(trending, requires='plugin x'),
            'unknown target': dict(trending, target='programs'),
            'foreign path': dict(trending, path='plugin://plugin.video.other/?x=1'),
            'executable path': dict(trending, path='script://skin.starlight/'),
            'feature without tiles': dict(trending, tiles=''),
            'bad id': dict(trending, id='Bad Id'),
            'duplicate id': dict(trending, id='movies'),
        }
        for name, row in bad.items():
            self.w.write_manifest(default_adapters()[:4] + [row])
            for call in (self.config.repair, lambda: self.config.commit(lambda doc: None), self.config.registry):
                with self.assertRaises(self.config.ConfigError, msg=name) as caught:
                    call()
                self.assertIn('configuration.json', str(caught.exception), name)
            self.assertEqual(self.w.strings, keep, name)
            self.assertEqual(self.w.calls, [], name)
        for shape in ('[]', json.dumps({'v': 2, 'hub_slots': 10, 'widget_slots': 18, 'adapters': {}}),
                      json.dumps({'v': 2, 'hub_slots': 10, 'widget_slots': 18, 'adapters': [1]}), '{'):
            self.w.capacity(shape)
            with self.assertRaises(self.config.ConfigError, msg=shape):
                self.config.repair()
            self.assertEqual(self.w.strings, keep)
        self.assertEqual(self.w.calls, [])

    def test_v1_manifest_has_no_fallback(self):
        self.w.capacity({'v': 1, 'hub_slots': 10, 'widget_slots': 18})
        for call in (self.config.repair, self.config.registry, self.config.capacity):
            with self.assertRaises(self.config.ConfigError):
                call()
        self.assertEqual(self.w.calls, [])

    def test_unchanged_repair_issues_no_writes_and_no_reload(self):
        self.repair_home()
        for _ in range(3):
            self.assertEqual(self.config.repair(), 'ok')
            self.config.flush()
        self.assertEqual(self.w.calls, [])

    def test_required_addon_install_disable_and_removal_recover_without_a_document_edit(self):
        self.repair_home()
        self.config.commit(lambda doc: doc['widgets'].append(
            {'id': 'pkc1', 'enabled': True, 'title': 'Trending', 'source': {'kind': 'adapter', 'id': 'discovertrending'},
             'shape': 'landscape', 'layout': 'row'}))
        self.config.flush()
        rev, enabled = self.w.skin('Starlight.Config.Applied'), 'System.AddonIsEnabled(%s)' % PKC
        self.assertEqual(self.w.skin('Home.Widget.6.State'), 'ready')
        self.assertTrue(self.w.skin('Home.Widget.6.Path'))
        for state in ('disabled', 'removed'):
            self.w.kodi.conditions.discard(enabled)
            self.w.calls.clear()
            self.config.repair()
            self.config.flush()
            self.assertEqual(self.w.skin('Home.Widget.6.State'), 'unavailable', state)
            self.assertEqual(self.w.skin('Home.Widget.6.Path'), '', state)
            self.assertEqual(self.w.skin('Home.Widget.6.Id'), 'pkc1', state)
            self.assertEqual(self.w.skin('Starlight.Config.Applied'), rev, state)
            self.assertEqual(self.w.calls.count('ReloadSkin()'), 1, state)
            self.w.calls.clear()
            self.config.repair()
            self.config.flush()
            self.assertEqual(self.w.calls, [], state)
            self.w.kodi.conditions.add(enabled)
            self.w.calls.clear()
            self.config.repair()
            self.config.flush()
            self.assertEqual(self.w.skin('Home.Widget.6.State'), 'ready', state)
            self.assertTrue(self.w.skin('Home.Widget.6.Path'), state)
            self.assertEqual(self.w.calls.count('ReloadSkin()'), 1, state)
        self.assertEqual(self.w.doc()['widgets'][-1]['source'], {'kind': 'adapter', 'id': 'discovertrending'})

    def test_manifest_changes_reach_the_projection_on_the_next_repair(self):
        self.repair_home()
        self.w.write_manifest(self.w.extra_adapter('movies', path='plugin://skin.starlight/?source=movies&part=wide'))
        self.config.repair()
        self.assertEqual(self.w.skin('Home.Widget.2.Path'), 'plugin://skin.starlight/?source=movies&part=wide')
        self.w.write_manifest([item for item in default_adapters() if item['id'] != 'next'])
        self.config.repair()
        self.assertEqual(self.w.skin('Home.Widget.3.State'), 'unavailable')
        self.w.slots(3, 4)
        self.config.repair()
        self.assertEqual(self.w.skin('Hub.3.Id'), 'music')
        self.assertEqual(self.w.skin('Home.Widget.4.Id'), 'episodes')
        self.w.slots(5, 6)
        self.config.repair()
        self.assertEqual((self.w.skin('Hub.4.Id'), self.w.skin('Hub.5.Id')), ('discover', 'livetv'))
        self.assertEqual(self.w.skin('Home.Widget.5.Id'), 'livetv')
        self.assertEqual(len(self.w.doc()['hubs']), 5)

    def test_native_board_projects_ready_with_plugin_split_urls(self):
        self.config.repair()
        path = 'videodb://movies/sets/?x=1&y=2'
        self.config.commit(lambda doc: doc['widgets'][1].update(
            layout='board', source={'kind': 'native', 'path': path, 'media': 'video'}))
        self.config.flush()
        encoded = 'videodb%3A%2F%2Fmovies%2Fsets%2F%3Fx%3D1%26y%3D2'
        want = {
            'State': 'ready', 'Path': path, 'Target': 'videos', 'BoardMode': 'native', 'Layout': 'board',
            'FeaturePath': 'plugin://skin.starlight/?source=native&part=feature&media=video&path=' + encoded,
            'TilesPath': 'plugin://skin.starlight/?source=native&part=tiles&media=video&path=' + encoded,
        }
        self.assertEqual({name: self.w.skin('Home.Widget.2.' + name) for name in want}, want)
        self.w.calls.clear()
        self.config.repair()
        self.config.flush()
        self.assertEqual(self.w.calls, [])
        self.config.commit(lambda doc: self.hub(doc, 'movies').update(label='Films'))
        self.assertEqual({name: self.w.skin('Home.Widget.2.' + name) for name in want}, want)
        self.assertEqual(self.w.doc()['widgets'][1]['layout'], 'board')

    def test_adapter_board_without_split_parts_stays_unsupported(self):
        self.w.put('Home.Episodes.Layout', 'board')
        self.config.repair()
        self.assertEqual(self.w.skin('Home.Widget.4.State'), 'unsupported')
        self.assertEqual(self.w.skin('Home.Widget.4.Path'), '')
        self.assertEqual(self.w.skin('Home.Widget.4.Layout'), 'board')

    def test_new_incompatible_board_is_rejected_before_any_write(self):
        self.config.repair()
        self.w.calls.clear()
        before = self.w.raw()
        for edit in (lambda doc: doc['widgets'][1].update(layout='board'),
                     lambda doc: doc['widgets'][0].update(source={'kind': 'adapter', 'id': 'movies'})):
            with self.assertRaises(self.config.ConfigError):
                self.config.commit(edit)
        self.assertEqual(self.w.raw(), before)
        self.assertEqual(self.w.calls, [])

    def test_board_capability_is_one_function_for_model_and_editor(self):
        adapters = self.config.registry()
        native = {'kind': 'native', 'path': 'videodb://movies/', 'media': 'video'}
        self.assertTrue(self.config.board_capable({'kind': 'adapter', 'id': 'continue'}, adapters))
        self.assertFalse(self.config.board_capable({'kind': 'adapter', 'id': 'movies'}, adapters))
        self.assertFalse(self.config.board_capable({'kind': 'adapter', 'id': 'gone'}, adapters))
        self.assertTrue(self.config.board_capable(native, adapters))
        self.assertFalse(hasattr(self.ui(), 'board_ok'))

    def test_old_layout_choices_migrate_once_and_old_keys_go(self):
        self.w.put('Home.Continue.Layout', 'hero')
        self.w.put('Home.Movies.Layout', 'poster')
        self.w.put('Home.Next.Layout', 'square')
        self.w.put('Home.Episodes.Layout', 'board')
        doc = self.repaired()
        widgets = {w['id']: w for w in doc['widgets']}
        self.assertEqual((widgets['continue']['layout'], widgets['continue']['shape']), ('hero', 'landscape'))
        self.assertEqual((widgets['movies']['layout'], widgets['movies']['shape']), ('row', 'poster'))
        self.assertEqual((widgets['next']['layout'], widgets['next']['shape']), ('row', 'square'))
        self.assertEqual((widgets['episodes']['layout'], widgets['episodes']['shape']), ('board', 'landscape'))
        for name in ('Continue', 'Movies', 'Next', 'Episodes'):
            self.assertEqual(self.w.skin('Home.%s.Layout' % name), '')

    def test_old_keys_stay_when_skin_is_not_starlight(self):
        self.w.put('Home.Continue.Layout', 'hero')
        self.w.skin_id = 'skin.other'
        with self.assertRaises(self.config.ConfigError):
            self.config.repair()
        self.assertEqual(self.w.skin('Home.Continue.Layout'), 'hero')
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), '')

    def test_valid_repair_without_changes_writes_nothing(self):
        self.config.repair()
        self.w.calls.clear()
        self.config.repair()
        self.assertEqual(self.w.calls, [])

    def test_repair_rebuilds_missing_and_stale_derived_keys(self):
        self.config.repair()
        self.w.strings.pop('hub.2.label')
        self.w.put('Hub.9.Label', 'stale')
        self.w.put('Starlight.Config.Applied', '')
        self.config.repair()
        self.assertEqual(self.w.skin('Hub.2.Label'), 'TV shows')
        self.assertEqual(self.w.skin('Hub.9.Label'), '')
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), str(self.w.doc()['rev']))

    def test_commit_clears_unused_tail_keys(self):
        self.config.repair()
        self.config.commit(lambda doc: doc['hubs'].pop())
        self.assertEqual(self.w.skin('Hub.5.Id'), '')
        self.assertEqual(self.w.skin('Hub.5.Label'), '')
        self.assertEqual(self.w.skin('Hub.4.Id'), 'discover')


class CommitTests(ConfigCase):
    def test_interrupted_projection_leaves_applied_empty_and_repair_heals(self):
        self.config.repair()
        self.w.count, self.w.fail_at = 0, 2
        with self.assertRaises(RuntimeError):
            self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), '')
        self.assertEqual(self.w.doc()['hubs'][0]['label'], 'Films')
        self.w.fail_at = None
        self.assertEqual(self.config.repair(), 'ok')
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), str(self.w.doc()['rev']))

    def test_repair_heals_an_interrupted_old_state(self):
        self.config.repair()
        doc = self.w.doc()
        doc['hubs'][0].update(label='Films', icon='home')
        doc['rev'] += 1
        self.w.write_raw(self.config.dumps(doc))
        self.w.put('Starlight.Config.Applied', '')
        self.config.repair()
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')
        self.assertEqual(self.w.skin('Hub.1.Icon'), 'home')
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), str(doc['rev']))

    def test_two_stable_id_edits_keep_both(self):
        self.config.repair()
        first = lambda doc: self.hub(doc, 'movies').update(label='Films')
        second = lambda doc: doc['widgets'][1].update(title='Cinema')
        self.config.commit(second)
        self.config.commit(first)
        doc = self.w.doc()
        self.assertEqual(doc['hubs'][0]['label'], 'Films')
        self.assertEqual(doc['widgets'][1]['title'], 'Cinema')

    def test_edit_of_a_removed_id_cancels_without_overwriting(self):
        self.config.repair()
        self.config.commit(lambda doc: doc['hubs'].pop(1))
        rev = self.w.doc()['rev']
        with self.assertRaises(self.config.Gone):
            self.config.commit(lambda doc: self.config.find(doc['hubs'], 'tv').update(label='x'))
        self.assertEqual(self.w.doc()['rev'], rev)
        self.assertNotIn('tv', [hub['id'] for hub in self.w.doc()['hubs']])

    def test_lock_failure_writes_nothing(self):
        self.config.repair()
        self.w.calls.clear()
        blocker = sqlite3.connect(str(self.w.tmp / 'temp' / 'starlight-config.db'), isolation_level=None)
        blocker.execute('BEGIN IMMEDIATE')
        try:
            with self.assertRaises(self.config.ConfigError):
                self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        finally:
            blocker.execute('ROLLBACK')
            blocker.close()
        self.assertEqual(self.w.calls, [])

    def test_edit_error_releases_the_lock(self):
        self.config.repair()
        with self.assertRaises(ZeroDivisionError):
            self.config.commit(lambda doc: 1 / 0)
        self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')

    def test_invalid_edit_result_is_refused(self):
        self.config.repair()
        before = self.w.raw()
        for edit in (lambda doc: doc['hubs'][0].update(icon='nope/../x'),
                     lambda doc: doc['hubs'][0].update(action={'t': 'builtin', 'c': 'Quit()'}),
                     lambda doc: doc['hubs'][0].update(label='')):
            with self.assertRaises(self.config.ConfigError):
                self.config.commit(edit)
        self.assertEqual(self.w.raw(), before)


class ValidationTests(ConfigCase):
    def test_paths(self):
        good = ['videodb://movies/titles/', 'musicdb://albums/', 'library://video/movies/',
                'special://videoplaylists/', 'special://musicplaylists/a.xsp',
                'special://profile/playlists/video/', 'plugin://plugin.video.x/?a=1&b=..',
                'pvr://channels/tv/']
        for path in good:
            self.assertEqual(self.config.valid_path(path), path)
        bad = ['', None, 5, 'script://x', 'addons://sources/video/', 'androidapp://x', 'file:///etc/passwd',
               '/etc/passwd', 'smb://host/share', 'http://x/', 'special://home/', 'special://profile/addon_data/',
               'special://profile/playlists/../x', 'plugin://plugin.video.x/../y', 'plugin://plugin.video.x/%2e%2e/y',
               'plugin://', 'plugin://bad id/', 'videodb://a\nb', 'videodb://movies/\ud800', 'videodb://' + 'a' * 2000]
        for path in bad:
            with self.assertRaises(self.config.ConfigError, msg=repr(path)):
                self.config.valid_path(path)

    def test_text_rejects_lone_surrogates(self):
        with self.assertRaises(self.config.ConfigError):
            self.config.text('Bad \ud800 Name')

    def test_actions(self):
        good = [{'t': 'window', 'w': 'discover'}, {'t': 'path', 'w': 'videos', 'p': 'videodb://movies/'},
                {'t': 'media', 'p': 'plugin://plugin.video.x/?play=1'}, {'t': 'media', 'k': 'movie', 'i': 4},
                {'t': 'addon', 'i': 'script.module-x_y.1'}]
        for action in good:
            self.assertEqual(self.config.valid_action(action), action)
        bad = [None, {}, {'t': 'builtin', 'c': 'Quit()'}, {'t': 'window', 'w': 'RunScript(x)'},
               {'t': 'window', 'w': 'discover', 'x': 1}, {'t': 'path', 'w': 'programs', 'p': 'videodb://movies/'},
               {'t': 'path', 'w': 'videos', 'p': 'script://x'}, {'t': 'media', 'k': 'tvshow', 'i': 4},
               {'t': 'media', 'k': 'movie', 'i': 0}, {'t': 'media', 'k': 'movie', 'i': True},
               {'t': 'media', 'k': 'movie'}, {'t': 'addon', 'i': 'x),Quit('}, {'t': 'addon', 'i': ''}]
        for action in bad:
            with self.assertRaises(self.config.ConfigError, msg=repr(action)):
                self.config.valid_action(action)

    def test_icons_come_from_the_skin_directory(self):
        self.assertEqual(self.config.icons(), sorted(ICONS))
        self.config.repair()
        with self.assertRaises(self.config.ConfigError):
            self.config.commit(lambda doc: doc['hubs'][0].update(icon='unknown'))
        self.config.commit(lambda doc: doc['hubs'][0].update(icon='home'))
        self.assertEqual(self.w.skin('Hub.1.Icon'), 'home')


class OpenTests(ConfigCase):
    def run_ui(self, command, **args):
        return self.ui().run(command, {key: str(value) for key, value in args.items()})

    def test_default_hubs_open_without_user_text_in_builtins(self):
        self.repair_home()
        self.w.calls.clear()
        self.run_ui('config.open', id='movies')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'),
                         [{'window': 'videos', 'parameters': ['videodb://movies/titles/', 'return']}])
        self.run_ui('config.open', id='music')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[1],
                         {'window': 'music', 'parameters': ['plugin://skin.starlight/?source=music', 'return']})
        self.run_ui('config.open', id='discover')
        self.run_ui('config.open', id='livetv')
        self.assertEqual(self.w.calls, ['ActivateWindow(11101)', 'ActivateWindow(11107)'])

    def test_hub_id_resolves_after_another_hub_is_removed(self):
        self.repair_home()
        self.config.commit(lambda doc: doc['hubs'].pop(0))
        self.run_ui('config.open', id='tv')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[0]['parameters'], ['videodb://tvshows/titles/', 'return'])

    def test_bad_slots_and_arguments_do_nothing(self):
        self.repair_home()
        self.w.calls.clear()
        for args in ({'id': ''}, {'id': 'missing'}, {'id': 'x),Quit()'}, {'id': 'movies', 'path': 'videodb://'}, {}, {'slot': '1'}):
            with self.assertRaises(ValueError, msg=repr(args)):
                self.ui().run('config.open', args)
        self.assertEqual(self.w.calls, [])
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'), [])

    def test_media_and_addon_actions_use_json_rpc(self):
        self.repair_home()

        def edit(doc):
            doc['hubs'][0]['action'] = {'t': 'media', 'k': 'movie', 'i': 7}
            doc['hubs'][1]['action'] = {'t': 'media', 'p': 'plugin://plugin.video.x/?a=%22b%22'}
            doc['hubs'][2]['action'] = {'t': 'addon', 'i': 'script.x'}
        self.config.commit(edit)
        self.w.calls.clear()
        for ident in ('movies', 'tv', 'music'):
            self.run_ui('config.open', id=ident)
        self.assertEqual(self.w.calls_to('Player.Open'),
                         [{'item': {'movieid': 7}, 'options': {'resume': True}},
                          {'item': {'file': 'plugin://plugin.video.x/?a=%22b%22'}}])
        self.assertEqual(self.w.calls_to('Addons.ExecuteAddon'), [{'addonid': 'script.x'}])
        self.assertEqual(self.w.calls, [])

    def test_every_typed_library_kind_resumes(self):
        for kind, (key, method) in self.config.KINDS.items():
            self.config.activate({'t': 'media', 'k': kind, 'i': 3})
            self.assertEqual(self.w.calls_to('Player.Open')[-1], {'item': {key: 3}, 'options': {'resume': True}})

    SUBS = [{'id': 's1', 'label': 'Albums', 'icon': 'music', 'action': {'t': 'path', 'w': 'music', 'p': 'musicdb://albums/'}},
            {'id': 's2', 'label': 'Find', 'icon': 'search', 'action': {'t': 'window', 'w': 'search'}},
            {'id': 's3', 'label': 'Mixes', 'icon': 'more', 'action': {'t': 'path', 'w': 'music', 'p': 'musicdb://genres/'}}]

    def with_subs(self):
        self.repair_home()
        self.config.commit(lambda doc: self.hub(doc, 'music').update(subs=[dict(sub) for sub in self.SUBS]))
        self.w.calls.clear()

    def hub_props(self):
        home = self.w.kodi.window(10000)
        return home.getProperty('Starlight.Hub'), home.getProperty('Starlight.Hub.Id')

    def test_hub_with_a_submenu_opens_a_native_menu_with_open_first_and_icons(self):
        self.with_subs()
        self.w.dialog.answer('select', 'Open Music')
        self.run_ui('config.open', id='music')
        heading, items, kwargs = self.w.dialog.menus[-1]
        self.assertEqual(heading, 'Music')
        self.assertIs(kwargs.get('useDetails'), True)
        self.assertEqual([item.label for item in items], ['Open Music', 'Albums', 'Find', 'Mixes'])
        icons = ['music', 'music', 'search', 'more']
        self.assertEqual([item.art['icon'] for item in items],
                         ['special://skin/media/icons/%s.png' % icon for icon in icons])
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'),
                         [{'window': 'music', 'parameters': ['plugin://skin.starlight/?source=music', 'return']}])
        self.assertEqual(self.hub_props(), ('custom', 'music'))

    def test_submenu_entry_opens_its_action_for_the_parent_hub(self):
        self.with_subs()
        self.w.dialog.answer('select', 'Mixes')
        self.run_ui('config.open', id='music')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'),
                         [{'window': 'music', 'parameters': ['musicdb://genres/', 'return']}])
        self.assertEqual(self.hub_props(), ('custom', 'music'))

    def test_canceled_menu_opens_and_writes_nothing(self):
        self.with_subs()
        self.run_ui('config.open', id='music')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'), [])
        self.assertEqual(self.w.calls, [])
        self.assertEqual(self.hub_props(), ('', ''))

    def test_chosen_submenu_id_is_retested_after_a_reorder(self):
        self.with_subs()
        ui = self.ui()
        real = ui.select

        def reorder_then_pick(heading, rows, *args, **kwargs):
            self.config.commit(lambda doc: self.config.move(self.hub(doc, 'music')['subs'], 's3', -2))
            return 3  # 'Mixes' as listed before the reorder
        ui.select = reorder_then_pick
        ui.run('config.open', {'id': 'music'})
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[-1]['parameters'][0], 'musicdb://genres/')
        ui.select = real

    def test_removed_chosen_submenu_entry_opens_nothing(self):
        self.with_subs()
        ui = self.ui()

        def remove_then_pick(heading, rows, *args, **kwargs):
            self.config.commit(lambda doc: self.hub(doc, 'music').update(subs=[]))
            return 1
        ui.select = remove_then_pick
        with self.assertRaises(self.config.Gone):
            ui.run('config.open', {'id': 'music'})
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'), [])
        self.assertEqual(self.hub_props(), ('', ''))

    def test_hub_without_entries_opens_directly_and_marks_the_custom_hub(self):
        self.repair_home()
        self.run_ui('config.open', id='movies')
        self.assertEqual(self.w.dialog.seen, [])
        self.assertEqual(self.hub_props(), ('custom', 'movies'))

    def test_fixed_pages_keep_their_native_identity(self):
        self.repair_home()
        self.config.commit(lambda doc: self.hub(doc, 'movies').update(action={'t': 'window', 'w': 'settings'}))
        self.w.kodi.window(10000).setProperty('Starlight.Hub', 'home')
        self.run_ui('config.open', id='movies')
        self.assertEqual(self.hub_props(), ('home', ''))

    def test_failed_activation_restores_the_previous_identity(self):
        self.repair_home()
        self.w.kodi.window(10000).setProperty('Starlight.Hub', 'home')
        self.w.kodi.responses['GUI.ActivateWindow'] = {'error': {'code': -1}}
        with self.assertRaises(Exception):
            self.run_ui('config.open', id='movies')
        self.assertEqual(self.hub_props(), ('home', ''))

    def pending_reload(self):
        """A repair over Home that left a structural refresh waiting for the command to exit."""
        self.w.put('Starlight.Config.Applied', '')
        self.config.repair()
        self.w.calls.clear()

    def open_with_pending_reload(self, ident, action=None):
        self.repair_home()
        if action:
            self.config.commit(lambda doc: self.hub(doc, ident).update(action=action))
            self.config.flush()
        self.pending_reload()
        self.run_ui('config.open', id=ident)
        return self.w.calls.count('ReloadSkin()')

    def test_successful_window_navigation_cancels_the_pending_home_reload(self):
        self.assertEqual(self.open_with_pending_reload('discover'), 0)
        self.assertEqual(self.w.calls, ['ActivateWindow(11101)'])
        self.assertEqual(self.open_with_pending_reload('livetv'), 0)
        for page in ('search', 'settings'):
            self.assertEqual(self.open_with_pending_reload('movies', {'t': 'window', 'w': page}), 0, page)

    def test_successful_path_navigation_cancels_the_pending_home_reload(self):
        self.assertEqual(self.open_with_pending_reload('movies'), 0)
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[-1]['window'], 'videos')
        self.assertEqual(self.open_with_pending_reload('music'), 0)

    def test_submenu_navigation_cancels_the_pending_home_reload(self):
        self.repair_home()
        self.config.commit(lambda doc: self.hub(doc, 'music')['subs'].append(
            {'id': 'a1', 'label': 'Albums', 'icon': 'music',
             'action': {'t': 'path', 'w': 'music', 'p': 'musicdb://albums/'}}))
        self.config.flush()
        self.pending_reload()
        self.w.dialog.answer('select', 'Albums')
        self.run_ui('config.open', id='music')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[-1]['parameters'], ['musicdb://albums/', 'return'])
        self.assertEqual(self.w.calls.count('ReloadSkin()'), 0)

    def test_canceled_menu_and_failed_navigation_keep_the_pending_home_reload(self):
        self.repair_home()
        self.config.commit(lambda doc: self.hub(doc, 'music')['subs'].append(
            {'id': 'a1', 'label': 'Albums', 'icon': 'music',
             'action': {'t': 'path', 'w': 'music', 'p': 'musicdb://albums/'}}))
        self.config.flush()
        self.pending_reload()
        self.run_ui('config.open', id='music')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'), [])
        self.assertEqual(self.w.calls.count('ReloadSkin()'), 1)
        self.w.kodi.responses['GUI.ActivateWindow'] = {'error': {'code': -1}}
        self.pending_reload()
        with self.assertRaises(Exception):
            self.run_ui('config.open', id='movies')
        self.assertEqual(self.w.calls.count('ReloadSkin()'), 1)

    def test_navigation_that_may_stay_on_home_keeps_the_pending_home_reload(self):
        playback = ({'t': 'media', 'k': 'song', 'i': 5}, {'t': 'media', 'p': 'plugin://plugin.audio.x/play'},
                    {'t': 'addon', 'i': 'script.example'}, {'t': 'window', 'w': 'home'})
        for action in playback:
            self.assertEqual(self.open_with_pending_reload('movies', action), 1, action)

    def test_removed_commands_are_unknown(self):
        self.repair_home()
        for command in ('config.submenu', 'config.pin'):
            with self.assertRaises(ValueError):
                self.ui().run(command, {'id': 'music'})
        self.assertFalse(hasattr(self.ui(), 'focused'))
        self.assertFalse(hasattr(self.ui(), 'open_submenu'))

    def test_removed_target_opens_nothing(self):
        self.repair_home()
        self.config.commit(lambda doc: doc['hubs'].__setitem__(0, dict(doc['hubs'][0], enabled=False)))
        self.w.calls.clear()
        with self.assertRaises(ValueError):
            self.run_ui('config.open', id='movies')
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'), [])


class HubEditorTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.repair_home()

    def edit(self, *answers, inputs=(), yes=()):
        self.w.dialog.answer('select', *answers)
        self.w.dialog.answer('input', *inputs)
        self.w.dialog.answer('yesno', *yes)
        self.ui().run('config.hubs', {})

    def test_rename_keeps_the_stable_id(self):
        self.edit('Movies', 'Name', inputs=['Films'])
        self.assertEqual(self.w.doc()['hubs'][0]['id'], 'movies')
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')

    def test_cancelled_name_writes_nothing(self):
        before = self.w.raw()
        self.w.calls.clear()
        self.edit('Movies', 'Name', inputs=[''])
        self.assertEqual(self.w.raw(), before)
        self.assertEqual(self.w.calls, [])

    def test_icon_choice_is_limited_to_skin_icons(self):
        self.edit('Movies', 'Icon', 'home')
        self.assertEqual(self.w.skin('Hub.1.Icon'), 'home')
        icons = [items for heading, items in self.w.dialog.seen if heading == 'Icon'][0]
        self.assertEqual(icons, sorted(ICONS))

    def test_icon_chooser_shows_each_icon_art_in_a_detailed_list(self):
        self.edit('Movies', 'Icon', 'home')
        heading, items, kwargs = [menu for menu in self.w.dialog.menus if menu[0] == 'Icon'][0]
        self.assertIs(kwargs.get('useDetails'), True)
        self.assertEqual([item.label for item in items], sorted(ICONS))
        for item in items:
            path = 'special://skin/media/icons/%s.png' % item.label
            self.assertEqual((item.art['icon'], item.art['thumb']), (path, path))
        self.assertEqual(self.w.skin('Hub.1.Icon'), 'home')

    def test_hide_and_show_follow_the_chosen_action_when_the_state_already_changed(self):
        ui = self.ui()
        locate = lambda doc: (doc['hubs'], 'tv')
        slots = self.config.capacity()[0]
        for name, enabled in (('Hide', False), ('Show', True)):
            for first in (True, False):
                self.config.commit(lambda doc: self.hub(doc, 'tv').update(enabled=first))
                entry = ui.current(locate)
                ui.handle(name, entry, 'hub', locate, slots)
                self.assertIs(self.hub(self.w.doc(), 'tv')['enabled'], enabled, (name, first))

    def test_show_of_an_already_enabled_entry_at_capacity_is_not_refused(self):
        ui = self.ui()
        self.w.slots(5, 18)
        locate = lambda doc: (doc['hubs'], 'movies')
        ui.handle('Show', ui.current(locate), 'hub', locate, 5)
        self.assertTrue(self.hub(self.w.doc(), 'movies')['enabled'])
        self.assertEqual(self.w.dialog.notices, [])
        self.assertFalse(hasattr(ui, 'toggle'))

    def test_validation_text_survives_the_commit_boundary(self):
        with self.assertRaises(self.config.ConfigError) as caught:
            self.config.commit(lambda doc: self.hub(doc, 'movies').update(label='x' * 61))
        self.assertEqual(str(caught.exception), 'Names use 1 to 60 characters.')
        with self.assertRaises(self.config.ConfigError) as caught:
            self.config.commit(lambda doc: self.hub(doc, 'movies').update(icon='Bad Icon'))
        self.assertEqual(str(caught.exception), 'That icon is not allowed.')
        with self.assertRaises(self.config.ConfigError) as caught:
            self.config.commit(lambda doc: doc['hubs'].append({'id': 'q'}))
        self.assertEqual(str(caught.exception), 'The settings have an unexpected shape.')
        self.edit('Movies', 'Name', inputs=['y' * 61])
        self.assertEqual(self.w.dialog.notices[-1], 'Names use 1 to 60 characters.')

    def test_hide_show_and_order(self):
        self.edit('TV shows', 'Hide')
        self.assertEqual(self.w.skin('Hub.2.Id'), 'music')
        self.assertFalse(self.w.doc()['hubs'][1]['enabled'])
        self.edit('TV shows (hidden)', 'Show')
        self.assertEqual(self.w.skin('Hub.2.Id'), 'tv')
        self.edit('Music', 'Move up')
        self.assertEqual([hub['id'] for hub in self.w.doc()['hubs']][:3], ['movies', 'music', 'tv'])
        self.assertEqual(self.w.skin('Hub.2.Id'), 'music')

    def test_show_is_refused_at_capacity(self):
        self.w.slots(5, 18)
        self.config.commit(lambda doc: self.hub(doc, 'tv').update(enabled=False))
        self.config.commit(lambda doc: doc['hubs'].append(
            {'id': 'x1', 'enabled': True, 'label': 'Extra', 'icon': 'more', 'subs': [],
             'action': {'t': 'window', 'w': 'search'}}))
        self.edit('TV shows (hidden)', 'Show')
        self.assertFalse(self.hub(self.w.doc(), 'tv')['enabled'])
        self.assertEqual(len(self.w.dialog.notices), 1)

    def test_remove_needs_confirmation_and_keeps_others(self):
        self.edit('Music', 'Remove', yes=[False])
        self.assertEqual(len(self.w.doc()['hubs']), 5)
        self.edit('Music', 'Remove', yes=[True])
        self.assertEqual([hub['id'] for hub in self.w.doc()['hubs']], ['movies', 'tv', 'discover', 'livetv'])

    def test_add_hub_with_a_page_action(self):
        self.edit('Add hub', 'Starlight page', 'Settings', 'home', inputs=['Control'])
        hub = self.w.doc()['hubs'][-1]
        self.assertEqual((hub['label'], hub['icon'], hub['action']), ('Control', 'home', {'t': 'window', 'w': 'settings'}))
        self.assertTrue(re.fullmatch(r'[0-9a-f]{8}', hub['id']))
        self.assertTrue(hub['enabled'])

    def test_cancel_at_each_add_stage_writes_nothing(self):
        before = self.w.raw()
        self.w.calls.clear()
        self.edit('Add hub')
        self.edit('Add hub', inputs=['Control'])
        self.edit('Add hub', 'Starlight page', 'Settings', inputs=['Control'])
        self.edit('Add hub', 'Starlight page', inputs=['Control'])
        self.assertEqual(self.w.raw(), before)
        self.assertEqual(self.w.calls, [])

    def test_removed_hub_during_edit_is_reported_and_other_edit_stays(self):
        def interfere():
            self.config.commit(lambda doc: doc['hubs'].pop(0))
        self.w.dialog.on_input = interfere
        self.edit('Movies', 'Name', inputs=['Films'])
        self.assertEqual([hub['id'] for hub in self.w.doc()['hubs']], ['tv', 'music', 'discover', 'livetv'])
        self.assertEqual(len(self.w.dialog.notices), 1)

    def test_dialog_input_runs_outside_the_lock(self):
        def probe():
            other = sqlite3.connect(str(self.w.tmp / 'temp' / 'starlight-config.db'), timeout=0, isolation_level=None)
            try:
                other.execute('BEGIN IMMEDIATE')
                other.execute('ROLLBACK')
            finally:
                other.close()
        self.w.dialog.on_input = probe
        self.edit('Movies', 'Name', inputs=['Films'])
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')

    def test_submenu_editor_add_rename_move_remove(self):
        self.edit('Music', 'Submenu', 'Add entry', 'Starlight page', 'Search', 'search', inputs=['Find'])
        subs = self.hub(self.w.doc(), 'music')['subs']
        self.assertEqual([s['label'] for s in subs], ['Find'])
        self.assertEqual(subs[0]['action'], {'t': 'window', 'w': 'search'})
        self.edit('Music', 'Submenu', 'Find', 'Name', inputs=['Look up'])
        self.assertEqual(self.hub(self.w.doc(), 'music')['subs'][0]['label'], 'Look up')
        self.edit('Music', 'Submenu', 'Look up', 'Remove', yes=[True])
        self.assertEqual(self.hub(self.w.doc(), 'music')['subs'], [])

    def test_unlimited_submenu_entries(self):
        for number in range(30):
            self.config.commit(lambda doc, n=number: self.hub(doc, 'music')['subs'].append(
                {'id': 's%d' % n, 'label': 'Entry %d' % n, 'icon': 'more', 'action': {'t': 'window', 'w': 'search'}}))
        self.assertEqual(len(self.hub(self.w.doc(), 'music')['subs']), 30)

    def test_back_levels_leave_without_writes(self):
        before = self.w.raw()
        self.edit('Movies', -1, -1)
        self.assertEqual(self.w.raw(), before)

    def test_damaged_document_is_kept_reported_and_never_prompts(self):
        self.w.write_raw('broken')
        self.edit('Movies', 'Name', inputs=['Films'])
        self.assertEqual(self.w.raw(), 'broken')
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'damaged')
        self.assertEqual(self.w.dialog.asked, [])
        self.assertEqual(len(self.w.dialog.notices), 1)


class WidgetEditorTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.repair_home()

    def edit(self, *answers, inputs=(), yes=()):
        self.w.dialog.answer('select', *answers)
        self.w.dialog.answer('input', *inputs)
        self.w.dialog.answer('yesno', *yes)
        self.ui().run('config.widgets', {})

    def widget(self, ident):
        return next(w for w in self.w.doc()['widgets'] if w['id'] == ident)

    def test_title_shape_layout_and_order(self):
        self.edit('Recently added movies', 'Title', inputs=['Films'])
        self.assertEqual(self.w.skin('Home.Widget.2.Title'), 'Films')
        self.edit('Films', 'Shape', 'Square')
        self.assertEqual(self.w.skin('Home.Widget.2.Shape'), 'square')
        self.edit('Films', 'Layout', 'Hero')
        self.assertEqual(self.w.skin('Home.Widget.2.Layout'), 'hero')
        self.edit('Films', 'Move up')
        self.assertEqual(self.w.skin('Home.Widget.1.Id'), 'movies')

    def test_board_is_offered_only_when_the_source_supports_it(self):
        self.edit('Recently added movies', 'Layout')
        self.assertEqual([i for h, i in self.w.dialog.seen if h == 'Layout'][-1], ['Row', 'Hero'])
        self.edit('Continue watching', 'Layout')
        self.assertEqual([i for h, i in self.w.dialog.seen if h == 'Layout'][-1], ['Row', 'Board', 'Hero'])
        self.config.commit(lambda doc: doc['widgets'][1].update(
            source={'kind': 'native', 'path': 'videodb://movies/sets/', 'media': 'video'}))
        self.edit('Recently added movies', 'Layout')
        self.assertEqual([i for h, i in self.w.dialog.seen if h == 'Layout'][-1], ['Row', 'Board', 'Hero'])

    def test_shape_is_offered_only_for_row(self):
        def menu(title):
            self.edit(title)
            return [items for heading, items in self.w.dialog.seen if heading == title][-1]
        self.assertIn('Shape', menu('Recently added movies'))
        self.assertNotIn('Shape', menu('Continue watching'))
        self.edit('Recently added movies', 'Layout', 'Hero')
        self.assertNotIn('Shape', menu('Recently added movies'))

    def test_incompatible_board_chosen_after_a_source_race_is_rejected(self):
        self.config.commit(lambda doc: doc['widgets'][1].update(source={'kind': 'adapter', 'id': 'continue'}))
        ui = self.ui()
        real = ui.select

        def race(heading, rows, *args, **kwargs):
            if heading == 'Layout':
                self.assertIn('Board', rows)
                # Another change swaps in a source without Board support while the dialog is open.
                self.config.commit(lambda doc: doc['widgets'][1].update(source={'kind': 'adapter', 'id': 'next'}))
                self.w.calls.clear()
                return rows.index('Board')
            return real(heading, rows, *args, **kwargs)
        ui.select = race
        self.w.dialog.answer('select', 'Recently added movies', 'Layout')
        try:
            ui.run('config.widgets', {})
        finally:
            ui.select = real
        stored = self.widget('movies')
        self.assertEqual((stored['layout'], stored['source']), ('row', {'kind': 'adapter', 'id': 'next'}))
        self.assertEqual(self.w.calls, [])
        self.assertEqual(len(self.w.dialog.notices), 1)
        self.assertIn('Board', self.w.dialog.notices[0])

    def test_widget_opens_directly_by_stable_id(self):
        self.w.dialog.answer('select', 'Title')
        self.w.dialog.answer('input', 'Films')
        self.ui().run('config.widgets', {'id': 'movies'})
        self.assertEqual(self.w.dialog.headings()[0], 'Recently added movies')
        self.assertNotIn('Widgets', self.w.dialog.headings())
        self.assertEqual(self.widget('movies')['title'], 'Films')

    def test_direct_widget_edit_follows_the_id_after_a_reorder(self):
        self.config.commit(lambda doc: self.config.move(doc['widgets'], 'movies', -1))
        self.w.dialog.answer('select', 'Hide')
        self.ui().run('config.widgets', {'id': 'movies'})
        self.assertFalse(self.widget('movies')['enabled'])
        self.assertTrue(self.widget('continue')['enabled'])

    def test_direct_widget_edit_of_a_removed_id_reports_it(self):
        self.ui().run('config.widgets', {'id': 'gone'})
        self.assertEqual(self.w.dialog.seen, [])
        self.assertEqual(len(self.w.dialog.notices), 1)

    def test_unavailable_slot_is_marked_in_the_editor_and_stays_editable(self):
        self.w.set_adapters([adapter('continue', 31011, parts=True)])
        self.config.commit(lambda doc: None)
        self.edit('Recently added movies (unavailable)', 'Title', inputs=['Films'])
        self.assertEqual(self.widget('movies')['title'], 'Films')
        self.assertEqual(self.widget('movies')['source'], {'kind': 'adapter', 'id': 'movies'})

    def test_add_a_native_widget_from_the_chooser(self):
        self.w.directories['videodb://'] = [
            {'label': 'Recently added movies', 'file': 'videodb://movies/', 'filetype': 'directory'}]
        self.w.directories['videodb://movies/'] = [
            {'label': 'Sets', 'file': 'videodb://movies/sets/', 'filetype': 'directory'},
            {'label': 'Film.mkv', 'file': 'videodb://movies/titles/1', 'filetype': 'file'}]
        self.w.directories['videodb://movies/sets/'] = []
        self.edit('Add widget', 'Video library', 'Recently added movies', 'Sets', 'Use this folder', inputs=['Film sets'])
        widget = self.w.doc()['widgets'][-1]
        self.assertEqual(widget['source'], {'kind': 'native', 'path': 'videodb://movies/sets/', 'media': 'video'})
        self.assertEqual((widget['title'], widget['shape'], widget['layout']), ('Film sets', 'poster', 'row'))
        self.assertEqual(self.w.skin('Home.Widget.6.Path'), 'videodb://movies/sets/')

    def test_chooser_title_defaults_to_the_folder_label(self):
        self.w.directories['videodb://'] = [{'label': 'Recently added movies', 'file': 'videodb://movies/', 'filetype': 'directory'}]
        self.w.directories['videodb://movies/'] = []
        self.edit('Add widget', 'Video library', 'Recently added movies', 'Use this folder', inputs=['x'])
        self.assertEqual(self.w.dialog.defaults, ['Recently added movies'])

    def test_add_an_adapter_widget(self):
        self.edit('Add widget', 'Starlight sources', 'Discover · Trending', inputs=['Trending'])
        widget = self.w.doc()['widgets'][-1]
        self.assertEqual(widget['source'], {'kind': 'adapter', 'id': 'discovertrending'})
        self.assertEqual(self.w.skin('Home.Widget.1.BoardMode'), 'adapter')

    def test_music_source_sets_the_music_target_and_square_shape(self):
        self.w.directories['musicdb://'] = [{'label': 'Albums', 'file': 'musicdb://albums/', 'filetype': 'directory'}]
        self.w.directories['musicdb://albums/'] = []
        self.edit('Add widget', 'Music library', 'Albums', 'Use this folder', inputs=['Albums'])
        widget = self.w.doc()['widgets'][-1]
        self.assertEqual((widget['source']['media'], widget['shape']), ('music', 'square'))
        self.assertEqual(self.w.skin('Home.Widget.6.Target'), 'music')

    def test_change_source_keeps_title_and_id(self):
        self.w.directories['videodb://'] = [{'label': 'Sets', 'file': 'videodb://sets/', 'filetype': 'directory'}]
        self.w.directories['videodb://sets/'] = []
        self.edit('Recently added movies', 'Source', 'Video library', 'Sets', 'Use this folder')
        widget = self.widget('movies')
        self.assertEqual(widget['title'], 'Recently added movies')
        self.assertEqual(widget['source']['path'], 'videodb://sets/')

    def test_cancel_at_each_chooser_stage_writes_nothing(self):
        self.w.directories['videodb://'] = [{'label': 'Recently added movies', 'file': 'videodb://movies/', 'filetype': 'directory'}]
        self.w.directories['videodb://movies/'] = []
        before = self.w.raw()
        self.w.calls.clear()
        self.edit('Add widget')
        self.edit('Add widget', 'Video library')
        self.edit('Add widget', 'Video library', 'Recently added movies')
        self.edit('Add widget', 'Video library', 'Recently added movies', 'Use this folder')
        self.edit('Add widget', 'Video library', 'Recently added movies', -1, -1, -1)
        self.edit('Add widget', 'Starlight sources', -1, -1)
        self.assertEqual(self.w.raw(), before)
        self.assertEqual(self.w.calls, [])

    def test_back_moves_to_the_parent_level(self):
        self.w.directories['videodb://'] = [{'label': 'Recently added movies', 'file': 'videodb://movies/', 'filetype': 'directory'}]
        self.w.directories['videodb://movies/'] = []
        self.edit('Add widget', 'Video library', 'Recently added movies', -1, 'Recently added movies', -1, -1, -1)
        self.assertEqual(self.w.dialog.headings(), [
            'Widgets', 'Choose source', 'Video library', 'Recently added movies', 'Video library', 'Recently added movies',
            'Video library', 'Choose source', 'Widgets'])

    def test_provider_error_keeps_the_current_level(self):
        self.w.directories['videodb://'] = [{'label': 'Broken', 'file': 'videodb://broken/', 'filetype': 'directory'},
                                           {'label': 'Fine', 'file': 'videodb://fine/', 'filetype': 'directory'}]
        self.w.directories['videodb://broken/'] = 'error'
        self.edit('Add widget', 'Video library', 'Broken', -1, -1, -1)
        self.assertEqual(self.w.dialog.headings().count('Video library'), 2)
        self.assertEqual(len(self.w.dialog.notices), 1)
        self.assertNotIn('videodb', self.w.dialog.notices[0])

    def test_missing_provider_is_a_message_not_a_crash(self):
        self.edit('Add widget', 'Video add-ons', -1)
        self.assertEqual(len(self.w.dialog.notices), 1)

    def test_unsafe_rows_are_not_offered(self):
        self.w.directories['videodb://'] = [
            {'label': 'Evil', 'file': 'script://evil', 'filetype': 'directory'},
            {'label': 'Up', 'file': 'plugin://x/../y', 'filetype': 'directory'},
            {'label': 'Good', 'file': 'videodb://good/', 'filetype': 'directory'},
            {'label': 'Clip', 'file': 'videodb://clip/1', 'filetype': 'file'}]
        self.edit('Add widget', 'Video library', -1, -1)
        listing = [items for h, items in self.w.dialog.seen if h == 'Video library'][0]
        self.assertEqual(listing, ['Use this folder', 'Good'])

    def test_favourites_use_typed_actions_only(self):
        self.w.kodi.responses['Favourites.GetFavourites'] = {'result': {'favourites': [
            {'title': 'Folder', 'type': 'window', 'window': 'videos', 'windowparameter': 'videodb://tvshows/titles/'},
            {'title': 'Music dir', 'type': 'window', 'window': 'music', 'windowparameter': 'musicdb://artists/'},
            {'title': 'Settings', 'type': 'window', 'window': 'settings', 'windowparameter': ''},
            {'title': 'Script', 'type': 'script', 'path': 'special://home/x.py'},
            {'title': 'App', 'type': 'androidapp', 'path': 'com.x'},
            {'title': 'Odd', 'type': 'unknown', 'path': 'Quit()'},
            {'title': 'Clip', 'type': 'media', 'path': 'plugin://plugin.video.x/?play=1'}]}}
        self.edit('Add widget', 'Favourites', 'Folder', inputs=['Shows'])
        self.assertEqual([items for h, items in self.w.dialog.seen if h == 'Favourites'][0], ['All favourites', 'Folder', 'Music dir'])
        widget = self.w.doc()['widgets'][-1]
        self.assertEqual(widget['source'], {'kind': 'native', 'path': 'videodb://tvshows/titles/', 'media': 'video'})
        self.assertEqual(self.w.calls_to('Favourites.GetFavourites')[0].get('properties'),
                         ['path', 'window', 'windowparameter'])

    def test_widget_capacity_counts_enabled_entries(self):
        self.w.slots(10, 5)
        self.edit('Add widget')
        self.assertEqual(len(self.w.doc()['widgets']), 5)
        self.assertEqual(len(self.w.dialog.notices), 1)
        self.assertNotIn('Choose source', self.w.dialog.headings())
        self.edit('Recently added movies', 'Hide')
        self.edit('Add widget', 'Starlight sources', 'Next up', inputs=['Again'])
        self.assertEqual(len(self.w.doc()['widgets']), 6)

    def test_remove_widget_with_confirmation(self):
        self.edit('Recently added movies', 'Remove', yes=[True])
        self.assertEqual([w['id'] for w in self.w.doc()['widgets']], ['continue', 'next', 'episodes', 'livetv'])
        self.assertEqual(self.w.skin('Home.Widget.5.Id'), '')


class ActionChooserTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.repair_home()

    def test_hub_action_from_a_folder_and_a_file(self):
        self.w.directories['plugin://plugin.video.x/'] = [
            {'label': 'Sub', 'file': 'plugin://plugin.video.x/?d=1', 'filetype': 'directory'},
            {'label': 'Play', 'file': 'plugin://plugin.video.x/?p=1', 'filetype': 'file'}]
        self.w.directories['addons://sources/video/'] = [
            {'label': 'X', 'file': 'plugin://plugin.video.x/', 'filetype': 'directory'}]
        self.w.dialog.answer('select', 'Movies', 'Action', 'Folder or file', 'Video add-ons', 'X', 'Play')
        self.ui().run('config.hubs', {})
        self.assertEqual(self.w.doc()['hubs'][0]['action'], {'t': 'media', 'p': 'plugin://plugin.video.x/?p=1'})
        self.w.dialog.answer('select', 'Movies', 'Action', 'Folder or file', 'Video add-ons', 'X', 'Use this folder')
        self.ui().run('config.hubs', {})
        self.assertEqual(self.w.doc()['hubs'][0]['action'],
                         {'t': 'path', 'w': 'videos', 'p': 'plugin://plugin.video.x/'})

    def test_hub_chooser_keeps_live_tv_and_omits_widget_adapters(self):
        self.w.dialog.answer('select', 'Movies', 'Action', 'Folder or file')
        self.ui().run('config.hubs', {})
        roots = [items for h, items in self.w.dialog.seen if h == 'Choose source'][0]
        self.assertNotIn('Starlight sources', roots)
        self.assertIn('Live TV', roots)

    def test_program_addon_action_uses_installed_addons_only(self):
        self.w.kodi.responses['Addons.GetAddons'] = {'result': {'addons': [
            {'addonid': 'script.tool', 'name': 'Tool', 'type': 'xbmc.python.script'}]}}
        self.w.dialog.answer('select', 'Movies', 'Action', 'Program add-on', 'Tool')
        self.ui().run('config.hubs', {})
        self.assertEqual(self.w.doc()['hubs'][0]['action'], {'t': 'addon', 'i': 'script.tool'})
        call = self.w.calls_to('Addons.GetAddons')[0]
        self.assertEqual((call['type'], call['enabled']), ('xbmc.addon.executable', True))


class PinTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.repair_home()

    def item(self, path, folder, label='Item', dbtype='', dbid=0, music=False):
        tag = types.SimpleNamespace(getMediaType=lambda: dbtype, getDbId=lambda: dbid)
        empty = types.SimpleNamespace(getMediaType=lambda: '', getDbId=lambda: 0)
        return types.SimpleNamespace(getPath=lambda: path, isFolder=lambda: folder, getLabel=lambda: label,
                                     getVideoInfoTag=lambda: empty if music else tag,
                                     getMusicInfoTag=lambda: tag if music else empty)

    def pin(self, item, *answers):
        self.w.dialog.answer('select', *answers)
        self.ui().pin(item)

    def test_folder_becomes_a_widget_with_the_folder_label(self):
        self.pin(self.item('videodb://movies/sets/', True, 'Sets'), 'Home widget')
        widget = self.w.doc()['widgets'][-1]
        self.assertEqual(widget['title'], 'Sets')
        self.assertEqual(widget['source'], {'kind': 'native', 'path': 'videodb://movies/sets/', 'media': 'video'})

    def test_folder_becomes_a_hub_submenu_entry(self):
        self.pin(self.item('musicdb://albums/', True, 'Albums'), 'Hub submenu', 'Music')
        subs = self.hub(self.w.doc(), 'music')['subs']
        self.assertEqual(subs[0]['label'], 'Albums')
        self.assertEqual(subs[0]['action'], {'t': 'path', 'w': 'music', 'p': 'musicdb://albums/'})
        self.assertIn(subs[0]['icon'], ICONS)

    def test_plugin_folder_asks_for_the_media_kind(self):
        self.pin(self.item('plugin://plugin.audio.x/?d=1', True, 'Mix'), 'Home widget', 'Music')
        self.assertEqual(self.w.doc()['widgets'][-1]['source']['media'], 'music')

    def test_plugin_folder_uses_the_active_window_when_known(self):
        self.w.kodi.conditions.add('Window.IsActive(music)')
        self.pin(self.item('plugin://plugin.audio.x/?d=1', True, 'Mix'), 'Home widget')
        self.assertEqual(self.w.doc()['widgets'][-1]['source']['media'], 'music')

    def test_library_movie_becomes_a_typed_shortcut(self):
        self.w.kodi.responses['VideoLibrary.GetMovieDetails'] = {'result': {'moviedetails': {'movieid': 9}}}
        self.pin(self.item('videodb://movies/titles/9', False, 'Heat', 'movie', 9), 'Movies')
        sub = self.hub(self.w.doc(), 'movies')['subs'][0]
        self.assertEqual(sub['action'], {'t': 'media', 'k': 'movie', 'i': 9})
        self.assertEqual(sub['label'], 'Heat')

    def test_missing_library_item_is_refused(self):
        self.w.kodi.responses['VideoLibrary.GetMovieDetails'] = {'error': {'code': -32602}}
        self.pin(self.item('videodb://movies/titles/9', False, 'Heat', 'movie', 9), 'Movies')
        self.assertEqual(self.hub(self.w.doc(), 'movies')['subs'], [])
        self.assertEqual(len(self.w.dialog.notices), 1)

    def test_song_identity_is_validated_with_the_music_library(self):
        self.w.kodi.responses['AudioLibrary.GetSongDetails'] = {'result': {'songdetails': {'songid': 3}}}
        self.pin(self.item('musicdb://songs/3', False, 'Song', 'song', 3, music=True), 'Music')
        self.assertEqual(self.hub(self.w.doc(), 'music')['subs'][0]['action'], {'t': 'media', 'k': 'song', 'i': 3})

    def test_plugin_file_becomes_a_path_shortcut_never_a_widget(self):
        self.pin(self.item('plugin://plugin.video.x/?play=1', False, 'Clip'), 'Music')
        self.assertEqual(self.hub(self.w.doc(), 'music')['subs'][0]['action'],
                         {'t': 'media', 'p': 'plugin://plugin.video.x/?play=1'})
        self.assertEqual(len(self.w.doc()['widgets']), 5)
        choices = [items for h, items in self.w.dialog.seen][0]
        self.assertNotIn('Home widget', choices)

    def test_unsafe_path_is_refused(self):
        before = self.w.raw()
        self.pin(self.item('script://evil', False, 'Bad'), 'Music')
        self.pin(self.item('smb://host/x', True, 'Bad'), 'Home widget')
        self.assertEqual(self.w.raw(), before)
        self.assertEqual(len(self.w.dialog.notices), 2)

    def test_cancel_at_each_pin_stage_writes_nothing(self):
        before = self.w.raw()
        self.pin(self.item('musicdb://albums/', True, 'Albums'))
        self.pin(self.item('musicdb://albums/', True, 'Albums'), 'Hub submenu')
        self.pin(self.item('plugin://plugin.audio.x/?d=1', True, 'Mix'), 'Home widget')
        self.assertEqual(self.w.raw(), before)

    def test_pin_with_no_enabled_hub_is_a_message(self):
        self.config.commit(lambda doc: doc['hubs'].clear())
        self.pin(self.item('plugin://plugin.video.x/?play=1', False, 'Clip'))
        self.assertEqual(len(self.w.dialog.notices), 1)

    def test_context_script_pins_the_focused_item(self):
        item = self.item('videodb://movies/sets/', True, 'Sets')
        sys.listitem = item
        self.addCleanup(lambda: delattr(sys, 'listitem'))
        self.w.dialog.answer('select', 'Home widget')
        namespace = {'__name__': '__main__'}
        source = (Path(__file__).resolve().parents[1] / 'context.py').read_text()
        exec(compile(source, 'context.py', 'exec'), namespace)
        self.assertEqual(self.w.doc()['widgets'][-1]['title'], 'Sets')

    def visible(self, **labels):
        """Evaluate the context item condition against list item labels."""
        import xml.etree.ElementTree as ET
        root = ET.parse(Path(__file__).resolve().parents[1] / 'addon.xml').getroot()
        points = [e for e in root.findall('extension') if e.get('point') == 'kodi.context.item']
        self.assertEqual(len(points), 1)
        item = points[0].find('menu/item')
        self.assertEqual(item.get('library'), 'context.py')
        self.assertTrue(item.find('label').text.strip())
        values = {'Starlight.Config.Applied': '4', 'ListItem.FolderPath': '', 'ListItem.DBType': '', 'ListItem.DBID': '0'}
        values.update({key.replace('_', '.'): value for key, value in labels.items()})
        return evaluate(item.find('visible').text, values)

    def test_context_item_is_hidden_outside_starlight(self):
        self.assertFalse(self.visible(Starlight_Config_Applied='', ListItem_FolderPath='videodb://movies/'))
        self.assertTrue(self.visible(ListItem_FolderPath='videodb://movies/'))

    def test_context_item_is_hidden_for_paths_the_helper_always_rejects(self):
        for path in ('smb://host/share/', 'nfs://host/x/', 'upnp://uuid/', 'file:///media/x', 'sources://video/',
                     'addons://sources/video/', 'special://home/', 'special://profile/addon_data/',
                     'favourites://item', 'http://x/', ''):
            self.assertFalse(self.visible(ListItem_FolderPath=path), path)
            with self.assertRaises(self.config.ConfigError):
                self.config.valid_path(path)

    def test_context_item_is_shown_for_supported_sources_and_typed_library_items(self):
        for path in ('videodb://movies/titles/', 'musicdb://albums/', 'library://video/', 'plugin://plugin.video.x/?a=1',
                     'pvr://channels/tv/', 'special://videoplaylists/a.xsp', 'special://musicplaylists/',
                     'special://profile/playlists/video/', 'favourites://'):
            self.assertTrue(self.visible(ListItem_FolderPath=path), path)
            self.config.valid_path(path)
        for kind in self.config.KINDS:
            self.assertTrue(self.visible(ListItem_FolderPath='smb://host/movie.mkv', ListItem_DBType=kind,
                                         ListItem_DBID='5'), kind)
        self.assertFalse(self.visible(ListItem_FolderPath='smb://host/movie.mkv', ListItem_DBType='movie',
                                      ListItem_DBID='0'))
        self.assertFalse(self.visible(ListItem_FolderPath='smb://host/movie.mkv', ListItem_DBType='tvshow',
                                      ListItem_DBID='5'))

    def test_typed_pin_keeps_a_filesystem_backed_library_item(self):
        self.w.kodi.responses['VideoLibrary.GetMovieDetails'] = {'result': {'moviedetails': {'movieid': 9}}}
        self.pin(self.item('smb://host/movies/heat.mkv', False, 'Heat', 'movie', 9), 'Movies')
        self.assertEqual(self.hub(self.w.doc(), 'movies')['subs'][0]['action'], {'t': 'media', 'k': 'movie', 'i': 9})


KODI_TOKEN = re.compile(r'\s*([!+|\[\]]|[A-Za-z.]+\((?:[^()]|\([^()]*\))*\))')


def evaluate(text, values):
    """Evaluate the Kodi boolean grammar used by the context item: ! + | [ ] and four String/Integer functions."""
    tokens, position = [], 0
    text = text.strip()
    while position < len(text):
        match = KODI_TOKEN.match(text, position)
        if not match:
            raise AssertionError('cannot parse %r at %d' % (text, position))
        tokens.append(match.group(1))
        position = match.end()

    def call(token):
        name, argument = token[:-1].split('(', 1)
        if name == 'String.IsEmpty':
            return not info(argument)
        first, second = argument.split(',', 1)
        if name == 'String.IsEqual':
            return info(first) == second
        if name == 'String.StartsWith':
            return info(first).startswith(second)
        if name == 'Integer.IsGreater':
            return int(info(first) or 0) > int(second)
        raise AssertionError(name)

    def info(argument):
        argument = argument[12:-1] if argument.startswith('Skin.String(') else argument
        return values.get(argument, '')

    def atom():
        token = tokens.pop(0)
        if token == '!':
            return not atom()
        if token == '[':
            result = either()
            assert tokens.pop(0) == ']'
            return result
        return call(token)

    def both():
        result = atom()
        while tokens and tokens[0] == '+':
            tokens.pop(0)
            result = atom() and result
        return result

    def either():
        result = both()
        while tokens and tokens[0] == '|':
            tokens.pop(0)
            result = both() or result
        return result
    result = either()
    assert not tokens, tokens
    return result


class DispatchTests(ConfigCase):
    def test_config_commands_load_lazily_and_route(self):
        default = importlib.import_module('default')
        self.assertNotIn('resources.lib.config_ui', sys.modules)
        self.repair_home()
        default.dispatch(['config.hubs'])
        self.assertIn('resources.lib.config_ui', sys.modules)
        self.assertEqual(self.w.dialog.headings()[0], 'Hubs')
        default.dispatch(['config.widgets'])
        self.assertEqual(self.w.dialog.headings()[1], 'Widgets')
        default.dispatch(['config.open', 'id=movies'])
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[0]['window'], 'videos')

    def test_config_repair_never_prompts_and_reset_confirms(self):
        default = importlib.import_module('default')
        self.w.write_raw('broken')
        default.dispatch(['config.repair'])
        default.dispatch(['config.repair'])
        self.assertEqual(self.w.raw(), 'broken')
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'damaged')
        self.assertEqual(self.w.dialog.asked, [])
        default.dispatch(['config.reset'])
        self.assertEqual(len(self.w.dialog.asked), 1)
        self.assertEqual(self.w.raw(), 'broken')
        self.w.dialog.answer('yesno', True)
        default.dispatch(['config.reset'])
        self.assertEqual(len(self.w.doc()['hubs']), 5)
        self.assertEqual(self.w.rejected(), 'broken')
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'ready')

    def test_config_arguments_are_checked(self):
        default = importlib.import_module('default')
        self.repair_home()
        bad = (['config.unknown'], ['config.open', 'slot=1', 'slot=2'], ['config.hubs', 'label=x'],
               ['config.pin'], ['config.submenu', 'id=music'], ['config.repair', 'id=movies'],
               ['config.reset', 'id=movies'], ['config.focus', 'path=videodb://'], ['config.focus', 'id=movies'],
               ['config.open'], ['config.open', 'id=x),Quit()'], ['config.widgets', 'id=BAD'],
               ['config.widgets', 'path=videodb://'], ['config.widgets', 'id=movies', 'x=1'], ['config.hubs', 'id=movies'])
        for argv in bad:
            with self.assertRaises(ValueError, msg=repr(argv)):
                default.dispatch(argv)
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow'), [])

    def test_focus_and_widget_id_commands_route(self):
        default = importlib.import_module('default')
        self.repair_home()
        default.dispatch(['config.focus'])
        self.w.dialog.answer('select', -1)
        default.dispatch(['config.widgets', 'id=movies'])
        self.assertEqual(self.w.dialog.headings(), ['Recently added movies'])

    def test_existing_commands_still_route(self):
        default = importlib.import_module('default')
        with self.assertRaises(ValueError):
            default.dispatch(['nonsense'])



class PerformanceTests(ConfigCase):
    def spy(self, name):
        calls = []
        original = getattr(self.config, name)

        def counted(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)
        setattr(self.config, name, counted)
        self.addCleanup(setattr, self.config, name, original)
        return calls

    def test_only_the_last_skin_write_waits(self):
        self.repair_home()
        self.w.waits.clear()
        self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        self.assertEqual(self.w.waits, [False, False, True])
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')
        self.w.waits.clear()
        self.config.skin_set_many({'Hub.1.Label': 'One', 'Hub.2.Label': 'Two'})
        self.assertEqual(self.w.waits, [False, True])
        self.assertEqual((self.w.skin('Hub.1.Label'), self.w.skin('Hub.2.Label')), ('One', 'Two'))

    def test_unchanged_repair_reads_no_file_takes_no_lock_and_scans_no_strings(self):
        self.repair_home()

        def fail(*args):
            raise AssertionError('unchanged repair did full work')
        self.config.read_raw = self.config.locked = self.config.publish = fail
        labels = []
        original = sys.modules['xbmc'].getInfoLabel
        sys.modules['xbmc'].getInfoLabel = lambda name: labels.append(name) or original(name)
        self.addCleanup(setattr, sys.modules['xbmc'], 'getInfoLabel', original)
        self.assertEqual(self.config.repair(), 'ok')
        self.assertEqual(sorted(labels), ['Skin.String(Starlight.Config.Applied)', 'Skin.String(Starlight.Config.Status)'])

    def test_every_signature_input_forces_a_full_repair(self):
        self.repair_home()
        enabled = 'System.AddonIsEnabled(%s)' % PKC
        changes = (
            lambda: self.w.put('Starlight.Config.Applied', ''),
            lambda: self.w.put('Starlight.Config.Status', 'damaged'),
            lambda: self.w.write_raw(self.w.raw().replace('"Movies"', '"Films"')),
            lambda: self.w.set_adapters(default_adapters()[:-1]),
            lambda: self.w.kodi.conditions.discard(enabled),
            lambda: self.w.kodi.conditions.add(enabled),
        )
        reads = self.spy('read_raw')
        for change in changes:
            reads.clear()
            change()
            self.assertEqual(self.config.repair(), 'ok')
            self.assertEqual(len(reads), 1)
            reads.clear()
            self.assertEqual(self.config.repair(), 'ok')
            self.assertEqual(reads, [])
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Films')
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'ready')

    def test_an_add_on_update_in_the_same_session_forces_a_full_repair(self):
        self.repair_home()
        reads = self.spy('read_raw')
        self.assertEqual(self.config.repair(), 'ok')
        self.assertEqual(reads, [])
        self.config._version = '999.0.0'
        self.assertEqual(self.config.repair(), 'ok')
        self.assertEqual(len(reads), 1)

    def test_a_damaged_result_is_remembered_until_the_file_changes(self):
        self.w.write_raw('broken')
        self.assertEqual(self.config.repair(), 'damaged')
        reads = self.spy('read_raw')
        self.assertEqual(self.config.repair(), 'damaged')
        self.assertEqual(reads, [])
        self.w.write_raw(self.config.dumps(dict(self.config.default_config(), rev=3)))
        self.assertEqual(self.config.repair(), 'ok')
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), '3')

    def test_a_healthy_hub_resolves_without_the_lock(self):
        self.repair_home()
        blocker = sqlite3.connect(str(self.w.tmp / 'temp' / 'starlight-config.db'), isolation_level=None)
        blocker.execute('BEGIN IMMEDIATE')
        try:
            self.assertEqual(self.config.active_hub('movies')['id'], 'movies')
            self.w.put('Starlight.Config.Applied', '')
            with self.assertRaises(self.config.ConfigError):
                self.config.active_hub('movies')
        finally:
            blocker.execute('ROLLBACK')
            blocker.close()
        self.assertEqual(self.config.active_hub('movies')['id'], 'movies')

    def test_skin_icons_are_listed_only_for_an_edit_that_adds_an_icon(self):
        self.repair_home()
        vfs = sys.modules['xbmcvfs']
        listed = []
        original = vfs.listdir
        vfs.listdir = lambda path: listed.append(path) or original(path)
        self.config.commit(lambda doc: doc['hubs'][0].update(label='Films'))
        self.assertEqual(listed, [])
        self.config.commit(lambda doc: doc['hubs'][0].update(icon='home'))
        self.assertEqual(len(listed), 1)
        with self.assertRaises(self.config.ConfigError):
            self.config.commit(lambda doc: doc['hubs'][0].update(icon='nothere'))

    def test_the_manifest_is_parsed_once_until_the_file_changes(self):
        reads = []
        real = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name == 'configuration.json':
                reads.append(path)
            return real(path, *args, **kwargs)
        Path.read_text = read_text
        self.addCleanup(setattr, Path, 'read_text', real)
        self.config.capacity()
        self.config.registry()
        self.config.skin_config()
        self.assertEqual(len(reads), 1)
        self.w.slots(4, 6)
        self.assertEqual(self.config.capacity(), (4, 6))
        self.assertEqual(len(reads), 2)
        self.w.capacity('broken')
        for _ in range(2):
            with self.assertRaises(self.config.ConfigError):
                self.config.capacity()
        self.assertEqual(len(reads), 4)

    def test_hub_lookup_checks_each_window_once(self):
        doc = self.repaired()
        checks = []
        original = sys.modules['xbmc'].getCondVisibility
        sys.modules['xbmc'].getCondVisibility = lambda name: checks.append(name) or original(name)
        self.addCleanup(setattr, sys.modules['xbmc'], 'getCondVisibility', original)
        self.config.hub_for(self.config.shown(doc['hubs'], 10), 'videodb://movies/titles/')
        self.assertEqual(len(checks), len(set(checks)))
        self.assertEqual(checks.count('Window.IsActive(videos)'), 1)


class ReviewCorrectionsTests(ConfigCase):
    def test_active_skin_is_required_even_when_capacity_exists(self):
        self.w.skin_id = 'skin.arctic.fuse.3'
        with self.assertRaises(self.config.ConfigError):
            self.config.commit(lambda doc: None)
        self.assertEqual(self.w.calls, [])

    def test_skin_switch_stops_further_writes(self):
        self.repair_home()
        self.w.calls.clear()
        self.w.skin_id = 'skin.arctic.fuse.3'
        with self.assertRaises(self.config.ConfigError):
            self.config.skin_set_many({'Hub.1.Label': 'Changed'})
        self.assertEqual(self.w.calls, [])

    def test_default_titles_and_live_tv_use_existing_native_routes(self):
        doc = self.repaired()
        self.assertEqual(doc['widgets'][1]['title'], 'Recently added movies')
        self.assertEqual(doc['widgets'][3]['title'], 'Recently added episodes')
        self.assertEqual(doc['widgets'][4]['source'], {
            'kind': 'native', 'path': 'pvr://channels/tv/All channels/?view=lastplayed', 'media': 'tv'})

    def test_native_path_punctuation_round_trips_as_data(self):
        path = 'plugin://plugin.video.example/?name="a,b()"&path=back\\slash&label=\u00e9'
        self.repair_home()
        self.config.commit(lambda doc: doc['widgets'][1].update(source={
            'kind': 'native', 'path': path, 'media': 'video'}))
        self.assertEqual(self.w.skin('Home.Widget.2.Path'), path)
        self.config.activate({'t': 'path', 'w': 'videos', 'p': path})
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[-1]['parameters'][0], path)

    def test_native_favourites_can_be_a_live_widget_source(self):
        ui = self.ui()
        self.w.kodi.responses['Favourites.GetFavourites'] = {'result': {'favourites': []}}
        self.w.dialog.answer('select', 'Favourites', 'All favourites')
        picked = ui.choose('widget')
        self.assertEqual(picked['source'], {'kind': 'native', 'path': 'favourites://', 'media': 'video'})

    def test_playlist_file_is_offered_as_a_widget_source(self):
        path = 'special://videoplaylists/Space.xsp'
        self.w.directories['special://videoplaylists/'] = [
            {'label': 'Space', 'file': path, 'filetype': 'file'}]
        self.w.dialog.answer('select', 'Video playlists', 'Space')
        picked = self.ui().choose('widget')
        self.assertEqual(picked['source']['path'], path)

    def test_delayed_open_keeps_the_id_captured_before_reorder(self):
        self.repair_home()
        captured = self.w.skin('Hub.1.Id')
        self.config.commit(lambda doc: self.config.move(doc['hubs'], captured, 1))
        self.ui().run('config.open', {'id': captured})
        self.assertEqual(self.w.calls_to('GUI.ActivateWindow')[-1]['parameters'][0],
                         'videodb://movies/titles/')

    def test_board_source_change_requires_a_layout_choice(self):
        self.repair_home()
        before = self.w.raw()
        self.w.dialog.answer('select', 'Continue watching', 'Source', 'Starlight sources',
                             'Recently added movies', -1, -1, -1)
        self.ui().run('config.widgets', {})
        self.assertEqual(self.w.raw(), before)

    def test_incomplete_projection_is_repaired_before_open(self):
        self.repair_home()
        self.w.put('Starlight.Config.Applied', '')
        self.w.put('Hub.1.Label', 'Incomplete')
        self.ui().run('config.open', {'id': 'movies'})
        self.assertEqual(self.w.skin('Hub.1.Label'), 'Movies')
        self.assertEqual(self.w.skin('Starlight.Config.Applied'), str(self.w.doc()['rev']))

class RefreshTests(ConfigCase):
    """Structural changes over Home refresh once, when the public command exits."""

    STRUCTURAL = (
        lambda doc: doc['widgets'][0].update(layout='hero'),
        lambda doc: doc['widgets'][1].update(shape='square'),
        lambda doc: doc['widgets'][1].update(source={'kind': 'native', 'path': 'musicdb://albums/', 'media': 'music'}),
        lambda doc: doc['widgets'][1].update(source={'kind': 'native', 'path': 'pvr://channels/tv/', 'media': 'tv'}),
        lambda doc: doc['widgets'][-1].update(enabled=False),
        lambda doc: doc['widgets'][-1].update(enabled=True),
    )

    def reloads(self):
        return self.w.calls.count('ReloadSkin()')

    def test_commit_and_repair_never_reload_by_themselves(self):
        self.config.repair()
        for edit in self.STRUCTURAL:
            self.config.commit(edit)
        self.assertEqual(self.reloads(), 0)

    def test_many_structural_edits_in_one_editor_session_reload_once_at_exit(self):
        self.ui().run('config.repair', {})
        self.w.calls.clear()
        seen = []
        ui = self.ui()
        real = ui.select

        def spy(heading, rows, *args, **kwargs):
            seen.append(self.reloads())
            return real(heading, rows, *args, **kwargs)
        ui.select = spy
        self.w.dialog.answer('select', 'Recently added movies', 'Layout', 'Hero', -1, 'Next up', 'Layout', 'Hero', -1, -1)
        ui.run('config.widgets', {})
        ui.select = real
        self.assertEqual(self.reloads(), 1)
        self.assertEqual(seen and max(seen), 0)
        self.assertEqual(self.w.calls[-1], 'ReloadSkin()')

    def test_reload_waits_for_the_lock_and_the_applied_revision(self):
        original = self.w.builtin

        def checked(command, wait=False):
            if command == 'ReloadSkin()':
                self.assertEqual(self.w.skin('Starlight.Config.Applied'), str(self.w.doc()['rev']))
                with self.config.locked():
                    pass
            original(command, wait)
        sys.modules['xbmc'].executebuiltin = checked
        self.ui().run('config.repair', {})
        self.assertEqual(self.reloads(), 1)

    def test_first_repair_over_home_reloads_once_at_exit(self):
        self.ui().run('config.repair', {})
        self.assertEqual(self.reloads(), 1)
        self.ui().run('config.repair', {})
        self.assertEqual(self.reloads(), 1)

    def test_no_refresh_outside_home(self):
        self.w.kodi.conditions.discard('Window.IsActive(home)')
        self.ui().run('config.repair', {})
        self.w.dialog.answer('select', 'Recently added movies', 'Layout', 'Hero')
        self.ui().run('config.widgets', {})
        self.assertEqual(self.w.skin('Home.Widget.2.Layout'), 'hero')
        self.config.repair()
        self.assertEqual(self.reloads(), 0)

    def test_departure_from_home_cancels_the_deferred_reload(self):
        self.config.repair()
        self.w.kodi.conditions.discard('Window.IsActive(home)')
        self.config.flush()
        self.assertEqual(self.reloads(), 0)
        self.w.kodi.conditions.add('Window.IsActive(home)')
        self.config.flush()
        self.assertEqual(self.reloads(), 0)

    def test_skin_change_cancels_the_deferred_reload(self):
        self.config.repair()
        self.w.skin_id = 'skin.other'
        self.config.flush()
        self.assertEqual(self.reloads(), 0)
        self.w.skin_id = 'skin.starlight'
        self.config.flush()
        self.assertEqual(self.reloads(), 0)

    def test_pin_over_home_reloads_once_when_the_pin_ends(self):
        self.config.repair()
        item = types.SimpleNamespace(getPath=lambda: 'videodb://movies/sets/', isFolder=lambda: True,
                                     getLabel=lambda: 'Sets', getVideoInfoTag=lambda: types.SimpleNamespace(
                                         getMediaType=lambda: '', getDbId=lambda: 0),
                                     getMusicInfoTag=lambda: types.SimpleNamespace(getMediaType=lambda: '', getDbId=lambda: 0))
        self.w.dialog.answer('select', 'Home widget')
        self.ui().pin(item)
        self.assertEqual(self.reloads(), 1)
        self.assertEqual(self.w.calls[-1], 'ReloadSkin()')

    def test_a_failed_command_still_flushes_a_saved_structure_change(self):
        self.config.repair()
        ui = self.ui()
        real = ui.select

        def fail_later(heading, rows, *args, **kwargs):
            if heading == 'Layout':
                self.config.commit(lambda doc: doc['widgets'][0].update(layout='hero'))
                raise RuntimeError('boom')
            return real(heading, rows, *args, **kwargs)
        ui.select = fail_later
        self.w.dialog.answer('select', 'Recently added movies', 'Layout')
        with self.assertRaises(RuntimeError):
            ui.run('config.widgets', {})
        ui.select = real
        self.assertEqual(self.reloads(), 1)

    def test_text_and_path_changes_need_no_refresh(self):
        self.config.repair()
        self.config.commit(lambda doc: doc['widgets'][1].update(
            source={'kind': 'native', 'path': 'musicdb://albums/', 'media': 'music'}))
        self.config.flush()
        self.w.calls.clear()
        self.w.dialog.answer('select', 'Movies', 'Name')
        self.w.dialog.answer('input', 'Films')
        self.ui().run('config.hubs', {})
        self.config.commit(lambda doc: doc['widgets'][1].update(title='Albums'))
        self.config.commit(lambda doc: doc['widgets'][1]['source'].update(path='musicdb://artists/'))
        self.config.flush()
        self.assertNotIn('ReloadSkin()', self.w.calls)

    def test_a_failed_projection_marks_nothing(self):
        self.config.repair()
        self.config.flush()
        self.w.calls.clear()
        self.w.drop.add('home.widget.1.layout')
        with self.assertRaises(self.config.ConfigError):
            self.config.commit(lambda doc: doc['widgets'][0].update(layout='hero'))
        self.config.flush()
        self.assertNotIn('ReloadSkin()', self.w.calls)

    def test_a_slot_state_change_is_structural(self):
        self.config.repair()
        self.config.flush()
        self.w.calls.clear()
        self.w.set_adapters([adapter('continue', 31011, parts=True)])
        self.config.commit(lambda doc: None)
        self.config.flush()
        self.assertEqual(self.reloads(), 1)


class FocusTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.repair_home()
        self.w.kodi.conditions.discard('Window.IsActive(home)')
        self.home = self.w.kodi.window(10000)

    def focus(self, role='home', ident='', active=(), folder=''):
        self.home.setProperty('Starlight.Hub', role)
        self.home.setProperty('Starlight.Hub.Id', ident)
        self.w.kodi.conditions.difference_update({c for c in self.w.kodi.conditions if c.startswith('Window.IsActive(')})
        self.w.kodi.conditions.update('Window.IsActive(%s)' % name for name in active)
        self.w.kodi.labels['Container.FolderPath'] = folder
        self.w.calls.clear()
        self.ui().run('config.focus', {})
        return self.home.getProperty('Starlight.Hub'), self.home.getProperty('Starlight.Hub.Id')

    def test_direct_entry_from_home_or_search_resolves_the_matching_hub(self):
        for role in ('home', 'search', ''):
            self.assertEqual(self.focus(role, '', ['videos'], 'videodb://movies/titles/'), ('custom', 'movies'), role)
        self.assertEqual(self.focus('home', '', ['videos'], 'videodb://tvshows/titles/12/'), ('custom', 'tv'))
        self.assertEqual(self.focus('home', '', ['music'], 'plugin://skin.starlight/?source=music&page=2'), ('custom', 'music'))
        self.assertEqual(self.focus('home', '', ['11101']), ('custom', 'discover'))
        self.assertEqual(self.focus('search', '', ['11107']), ('custom', 'livetv'))
        self.assertEqual(self.w.calls, [])

    def test_the_most_specific_folder_wins(self):
        self.config.commit(lambda doc: doc['hubs'].append(
            {'id': 'sets', 'enabled': True, 'label': 'Sets', 'icon': 'more', 'subs': [],
             'action': {'t': 'path', 'w': 'videos', 'p': 'videodb://movies/sets/'}}))
        self.assertEqual(self.focus('home', '', ['videos'], 'videodb://movies/sets/4/'), ('custom', 'sets'))
        self.assertEqual(self.focus('home', '', ['videos'], 'videodb://movies/titles/'), ('custom', 'movies'))

    def test_every_native_pvr_window_belongs_to_the_live_tv_hub(self):
        for window in PVR_WINDOWS:
            self.assertEqual(self.focus('home', '', [window], 'pvr://%s/' % window), ('custom', 'livetv'), window)
            self.assertEqual(self.focus('search', '', [window], ''), ('custom', 'livetv'), window)
        self.assertEqual(self.focus('home', '', ['11107']), ('custom', 'livetv'))

    def test_pvr_windows_follow_an_explicit_folder_before_the_live_tv_hub(self):
        self.config.commit(lambda doc: doc['hubs'].append(
            {'id': 'fav', 'enabled': True, 'label': 'Favourites', 'icon': 'more', 'subs': [],
             'action': {'t': 'path', 'w': 'tvchannels', 'p': 'pvr://channels/tv/Favourites/'}}))
        self.assertEqual(self.focus('home', '', ['tvchannels'], 'pvr://channels/tv/Favourites/'), ('custom', 'fav'))
        self.assertEqual(self.focus('home', '', ['tvguide'], 'pvr://guide/tv/'), ('custom', 'livetv'))
        self.config.commit(lambda doc: self.hub(doc, 'livetv').update(enabled=False))
        self.assertEqual(self.focus('home', '', ['tvguide'], 'pvr://guide/tv/'), ('custom', 'fav'))

    def test_a_music_hub_owns_native_music_pages_through_the_unique_window(self):
        self.assertEqual(self.focus('home', '', ['music'], 'musicdb://artists/12/'), ('custom', 'music'))
        self.assertEqual(self.focus('search', '', ['music'], ''), ('custom', 'music'))
        self.config.commit(lambda doc: doc['hubs'].append(
            {'id': 'more', 'enabled': True, 'label': 'More', 'icon': 'more', 'subs': [],
             'action': {'t': 'path', 'w': 'music', 'p': 'musicdb://albums/'}}))
        self.assertEqual(self.focus('home', '', ['music'], 'musicdb://albums/3/'), ('custom', 'more'))
        self.assertEqual(self.focus('home', '', ['music'], 'musicdb://artists/12/'), ('home', ''))

    def test_the_shared_videos_window_stays_unmarked_unless_one_hub_owns_it(self):
        self.assertEqual(self.focus('home', '', ['videos'], 'addons://sources/video/'), ('home', ''))
        self.assertEqual(self.focus('search', '', ['videos'], ''), ('search', ''))
        self.config.commit(lambda doc: self.hub(doc, 'tv').update(enabled=False))
        self.assertEqual(self.focus('home', '', ['videos'], 'addons://sources/video/'), ('custom', 'movies'))

    def test_the_current_page_replaces_another_valid_custom_hub(self):
        self.assertEqual(self.focus('custom', 'tv', ['videos'], 'videodb://movies/titles/'), ('custom', 'movies'))
        self.assertEqual(self.focus('custom', 'music', ['tvguide'], 'pvr://guide/tv/'), ('custom', 'livetv'))
        self.assertEqual(self.focus('custom', 'livetv', ['music'], 'musicdb://artists/1/'), ('custom', 'music'))

    def test_a_valid_custom_hub_is_preserved_when_no_hub_matches_the_page(self):
        self.assertEqual(self.focus('custom', 'tv', ['programs'], 'addons://'), ('custom', 'tv'))
        self.assertEqual(self.focus('custom', 'tv', ['videos'], 'addons://sources/video/'), ('custom', 'tv'))
        self.assertEqual(self.focus('custom', 'tv', ['videos'], 'videodb://tvshows/titles/3/'), ('custom', 'tv'))

    def test_a_stale_custom_hub_is_resolved_again(self):
        self.assertEqual(self.focus('custom', 'gone', ['videos'], 'videodb://movies/titles/'), ('custom', 'movies'))
        self.config.commit(lambda doc: self.hub(doc, 'tv').update(enabled=False))
        self.assertEqual(self.focus('custom', 'tv', ['videos'], 'videodb://movies/titles/'), ('custom', 'movies'))

    def test_hidden_hub_is_not_matched_and_unmatched_pages_change_nothing(self):
        self.config.commit(lambda doc: [self.hub(doc, ident).update(enabled=False) for ident in ('movies', 'tv')])
        self.assertEqual(self.focus('home', '', ['videos'], 'videodb://movies/titles/'), ('home', ''))
        self.assertEqual(self.focus('search', '', ['programs'], 'addons://'), ('search', ''))

    def test_fixed_settings_identity_is_kept(self):
        self.assertEqual(self.focus('settings', '', ['videos'], 'videodb://movies/titles/'), ('settings', ''))

    def test_fixed_page_hubs_are_never_resolved(self):
        self.config.commit(lambda doc: self.hub(doc, 'movies').update(action={'t': 'window', 'w': 'search'}))
        self.assertEqual(self.focus('home', '', ['11100'], ''), ('home', ''))

    def test_missing_or_damaged_documents_do_nothing(self):
        self.w.write_raw('broken')
        self.assertEqual(self.focus('home', '', ['videos'], 'videodb://movies/titles/'), ('home', ''))
        self.w.config_file().unlink()
        self.w.strings.clear()
        self.assertEqual(self.focus('home', '', ['videos'], 'videodb://movies/titles/'), ('home', ''))


class ResetTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.w.write_raw('broken')
        self.config.repair()

    def reset(self, *answers):
        self.w.dialog.answer('yesno', *answers)
        self.ui().run('config.reset', {})

    def test_declined_reset_changes_nothing_and_never_repeats(self):
        self.w.calls.clear()
        self.reset(False)
        self.assertEqual(len(self.w.dialog.asked), 1)
        self.config.repair()
        self.ui().run('config.repair', {})
        self.assertEqual(len(self.w.dialog.asked), 1)
        self.assertEqual(self.w.raw(), 'broken')
        self.assertEqual(self.w.calls, [])

    def test_confirmed_reset_replaces_the_exact_raw_text_and_keeps_it(self):
        self.reset(True)
        self.assertEqual(len(self.w.doc()['hubs']), 5)
        self.assertEqual(self.w.rejected(), 'broken')
        self.assertEqual(self.w.skin('Starlight.Config.Status'), 'ready')

    def test_raw_text_changed_while_asking_is_not_replaced(self):
        original = self.w.dialog.yesno

        def change_then_confirm(*args, **kwargs):
            self.w.write_raw('someone else fixed or changed this')
            return True
        self.w.dialog.yesno = change_then_confirm
        self.ui().run('config.reset', {})
        self.w.dialog.yesno = original
        self.assertEqual(self.w.raw(), 'someone else fixed or changed this')
        self.assertEqual(len(self.w.dialog.notices), 1)

    def test_reset_of_healthy_settings_is_refused(self):
        self.reset(True)
        asked = len(self.w.dialog.asked)
        before = self.w.raw()
        self.reset(True)
        self.assertEqual(self.w.raw(), before)
        self.assertEqual(len(self.w.dialog.asked), asked)
        self.assertEqual(len(self.w.dialog.notices), 1)


if __name__ == '__main__':
    unittest.main()
