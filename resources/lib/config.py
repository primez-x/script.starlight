"""Starlight Home configuration: one JSON file, derived skin strings, one lock.

The document lives in special://profile/addon_data/script.starlight/home.json and writes
atomically. The skin reads only the derived Hub.N.* and Home.Widget.N.* strings while
Starlight.Config.Applied equals the document revision. Every projection uses stock Kodi
Skin.SetString and Skin.Reset builtins with Applied cleared first and set last.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid
from urllib.parse import quote as url_quote, unquote, urlsplit

import xbmc
import xbmcvfs

from .kodi import RpcError, home, rpc

PROFILE_DIR = 'special://profile/addon_data/script.starlight/'
CONFIG_FILE = 'home.json'
REJECTED_FILE = 'home.json.rejected'
APPLIED = 'Starlight.Config.Applied'
STATUS = 'Starlight.Config.Status'
# Home window property: the file, manifest and skin state that the last healthy projection saw.
SIGNATURE = 'Starlight.Config.Signature'
SKIN = 'skin.starlight'
HUB = 'Starlight.Hub'
HUB_ID = 'Starlight.Hub.Id'
MANIFEST = 'special://skin/resources/configuration.json'
LOCK_TIMEOUT = 10

# Defaults live only here: id, localized string, fallback text, icon, action or shape and layout.
DEFAULT_CONFIG = {
    'hubs': (
        ('movies', 31003, 'Movies', 'movies', {'t': 'path', 'w': 'videos', 'p': 'videodb://movies/titles/'}),
        ('tv', 31004, 'TV shows', 'tv', {'t': 'path', 'w': 'videos', 'p': 'videodb://tvshows/titles/'}),
        ('music', 31005, 'Music', 'music',
         {'t': 'path', 'w': 'music', 'p': 'plugin://skin.starlight/?source=music'}),
        ('discover', 31006, 'Discover', 'discover', {'t': 'window', 'w': 'discover'}),
        ('livetv', 31665, 'Live TV', 'livetv', {'t': 'window', 'w': 'livetv'}),
    ),
    'widgets': (
        ('continue', 31011, 'Continue watching', 'landscape', 'board'),
        ('movies', 31012, 'Recently added movies', 'poster', 'row'),
        ('next', 31013, 'Next up', 'landscape', 'row'),
        ('episodes', 31014, 'Recently added episodes', 'landscape', 'row'),
        ('livetv', 31665, 'Live TV', 'landscape', 'row'),
    ),
}
LEGACY = {'continue': 'Home.Continue.Layout', 'movies': 'Home.Movies.Layout',
          'next': 'Home.Next.Layout', 'episodes': 'Home.Episodes.Layout'}
# Fixed custom pages cannot be opened through JSON-RPC, so each has a fixed builtin argument.
PAGES = {'search': '11100', 'home': 'Home', 'discover': '11101', 'livetv': '11107', 'settings': '11102'}
KINDS = {'movie': ('movieid', 'VideoLibrary.GetMovieDetails'),
         'episode': ('episodeid', 'VideoLibrary.GetEpisodeDetails'),
         'musicvideo': ('musicvideoid', 'VideoLibrary.GetMusicVideoDetails'),
         'song': ('songid', 'AudioLibrary.GetSongDetails'),
         'album': ('albumid', 'AudioLibrary.GetAlbumDetails')}
SHAPES = ('poster', 'landscape', 'square')
LAYOUTS = ('row', 'board', 'hero')
MEDIA = {'video': 'videos', 'music': 'music', 'tv': 'tvchannels'}
WINDOWS = ('videos', 'music', 'tvchannels')
# Native Live TV and Radio pages (WindowTranslator.cpp). The tvchannels window token and the Live TV page cover every one of these pages.
PVR = ('tvchannels', 'tvguide', 'tvrecordings', 'tvtimers', 'tvtimerrules', 'tvsearch',
       'radiochannels', 'radioguide', 'radiorecordings', 'radiotimers', 'radiotimerrules', 'radiosearch')
SCHEMES = ('videodb', 'musicdb', 'library', 'plugin', 'pvr', 'special', 'favourites')
SPECIAL = ('videoplaylists', 'musicplaylists', 'profile')
HUB_FIELDS = ('Id', 'Label', 'Icon')
WIDGET_FIELDS = ('Id', 'Title', 'Shape', 'Layout', 'Path', 'Target', 'FeaturePath', 'TilesPath', 'BoardMode', 'State')
# A change to one of these makes the skin choose different controls, so Home needs a reload.
STRUCTURE = ('Layout', 'Shape', 'BoardMode', 'Target', 'State')
FIXED_PAGES = ('home', 'search', 'settings')
ID = re.compile(r'[a-z0-9]{1,16}')
ICON = re.compile(r'[a-z0-9_]{1,32}')
ADDON = re.compile(r'[A-Za-z0-9_.\-]{1,100}')
ADAPTER_FIELDS = ('id', 'label', 'label_prefix', 'requires', 'target', 'path', 'feature', 'tiles')
CONTROL = re.compile(r'[\x00-\x1f\x7f]')


class ConfigError(ValueError):
    """A problem the user can read and act on."""


class Malformed(ConfigError):
    """The stored document fails validation."""


class Gone(ConfigError):
    """An edit names a stable id that no longer exists."""


# Validation

def count(value):
    return type(value) is int and value >= 0


def one_of(value, options):
    return isinstance(value, str) and value in options


def keys(value, names):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ConfigError('The settings have an unexpected shape.')
    return value


def _valid_utf8(value):
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def text(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 60 or CONTROL.search(value) or not _valid_utf8(value):
        raise ConfigError('Names use 1 to 60 characters.')
    return value


def valid_path(path):
    if not isinstance(path, str) or not 1 <= len(path) <= 1024 or CONTROL.search(path) or not _valid_utf8(path):
        raise ConfigError('That path is not allowed.')
    parts = urlsplit(path)
    if path == 'favourites://':
        return path
    if parts.scheme == 'favourites':
        raise ConfigError('That path is not allowed.')
    if parts.scheme not in SCHEMES or not parts.netloc and parts.scheme not in ('videodb', 'musicdb'):
        raise ConfigError('That path is not allowed.')
    if parts.scheme == 'plugin' and not ADDON.fullmatch(parts.netloc):
        raise ConfigError('That path is not allowed.')
    if parts.scheme == 'special' and (parts.netloc not in SPECIAL or parts.netloc == 'profile'
                                      and not parts.path.startswith('/playlists/')):
        raise ConfigError('That path is not allowed.')
    if any(segment in ('.', '..') for segment in unquote(parts.path).replace('\\', '/').split('/')):
        raise ConfigError('That path is not allowed.')
    return path


def valid_action(action):
    kind = action.get('t') if isinstance(action, dict) else None
    if kind == 'window' and keys(action, ('t', 'w')) and one_of(action['w'], PAGES):
        return action
    if kind == 'path' and keys(action, ('t', 'w', 'p')) and one_of(action['w'], WINDOWS):
        valid_path(action['p'])
        return action
    if kind == 'media' and set(action) == {'t', 'p'}:
        valid_path(action['p'])
        return action
    if (kind == 'media' and set(action) == {'t', 'k', 'i'} and one_of(action['k'], KINDS)
            and type(action['i']) is int and action['i'] > 0):
        return action
    if kind == 'addon' and keys(action, ('t', 'i')) and isinstance(action['i'], str) and ADDON.fullmatch(action['i']):
        return action
    raise ConfigError('That action is not allowed.')


def valid_source(source):
    kind = source.get('kind') if isinstance(source, dict) else None
    if kind == 'adapter' and keys(source, ('kind', 'id')) and isinstance(source['id'], str) and ID.fullmatch(source['id']):
        return source
    if kind == 'native' and keys(source, ('kind', 'path', 'media')) and one_of(source['media'], MEDIA):
        valid_path(source['path'])
        return source
    raise ConfigError('That source is not allowed.')


def identifier(value, seen):
    if not isinstance(value, str) or not ID.fullmatch(value) or value in seen:
        raise ConfigError('The settings have a bad id.')
    seen.add(value)


def valid_icon(value):
    if not isinstance(value, str) or not ICON.fullmatch(value):
        raise ConfigError('That icon is not allowed.')


def validate(doc):
    keys(doc, ('v', 'rev', 'hubs', 'widgets'))
    if doc['v'] != 1 or type(doc['v']) is not int or not count(doc['rev']):
        raise ConfigError('The settings version is not supported.')
    if not isinstance(doc['hubs'], list) or not isinstance(doc['widgets'], list):
        raise ConfigError('The settings have an unexpected shape.')
    seen = set()
    for hub in doc['hubs']:
        keys(hub, ('id', 'enabled', 'label', 'icon', 'action', 'subs'))
        identifier(hub['id'], seen)
        if type(hub['enabled']) is not bool or not isinstance(hub['subs'], list):
            raise ConfigError('The settings have an unexpected shape.')
        text(hub['label'])
        valid_icon(hub['icon'])
        valid_action(hub['action'])
        inner = set()
        for sub in hub['subs']:
            keys(sub, ('id', 'label', 'icon', 'action'))
            identifier(sub['id'], inner)
            text(sub['label'])
            valid_icon(sub['icon'])
            valid_action(sub['action'])
    seen = set()
    for widget in doc['widgets']:
        keys(widget, ('id', 'enabled', 'title', 'source', 'shape', 'layout'))
        identifier(widget['id'], seen)
        if type(widget['enabled']) is not bool or not one_of(widget['shape'], SHAPES) or not one_of(widget['layout'], LAYOUTS):
            raise ConfigError('The settings have an unexpected shape.')
        text(widget['title'])
        valid_source(widget['source'])
    return doc


def parse(raw):
    try:
        if not isinstance(raw, str):
            raise ValueError('Document text is required.')
        raw.encode('utf-8')
        return validate(json.loads(raw))
    except (ValueError, UnicodeEncodeError, RecursionError) as error:
        raise Malformed('The Starlight Home settings are damaged.') from error


def icon_set(doc):
    return {entry['icon'] for hub in doc['hubs'] for entry in [hub] + hub['subs']}


# File and skin boundary

def config_path():
    return Path(xbmcvfs.translatePath(PROFILE_DIR)) / CONFIG_FILE


def rejected_path():
    return Path(xbmcvfs.translatePath(PROFILE_DIR)) / REJECTED_FILE


def read_raw():
    path = config_path()
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ConfigError('Starlight could not read the Home settings file.') from error
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return data.decode('utf-8', errors='surrogateescape')


def write_atomic(path, content):
    data = content.encode('utf-8') if isinstance(content, str) else content
    tmp = path.parent / (path.name + '.%s.tmp' % uuid.uuid4().hex)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            directory = os.open(str(path.parent), os.O_RDONLY)
        except OSError:
            directory = -1
        if directory >= 0:
            try:
                os.fsync(directory)
            except OSError:
                pass
            finally:
                os.close(directory)
    except OSError as error:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise ConfigError('Starlight could not save the Home settings file.') from error


def require_skin():
    if xbmc.getSkinDir() != SKIN:
        raise ConfigError('Open Starlight before changing Home.')


def skin_get(name):
    return xbmc.getInfoLabel('Skin.String(' + name + ')')


def quote(value):
    # Kodi SplitParams reverses the escapes from StringUtils::Paramify.
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def skin_set(name, value, wait=True):
    require_skin()
    if value:
        xbmc.executebuiltin('Skin.SetString(' + quote(name) + ',' + quote(value) + ')', wait)
    else:
        xbmc.executebuiltin('Skin.Reset(' + quote(name) + ')', wait)


def skin_set_many(values, applied=None):
    """Apply changed keys with stock Kodi builtins, clearing Applied first and setting Applied last.

    Kodi runs builtins in FIFO order on the GUI thread. Every write except the last is posted
    without a wait, and the last write waits, so the batch costs one GUI round trip.
    """
    require_skin()
    if not values:
        return
    writes = []
    if applied is not None and skin_get(APPLIED):
        writes.append((APPLIED, ''))
    writes.extend((name, values[name]) for name in sorted(values) if name != APPLIED)
    if applied is not None:
        writes.append((APPLIED, applied))
    elif APPLIED in values:
        writes.append((APPLIED, values[APPLIED]))
    last = len(writes) - 1
    for index, (name, value) in enumerate(writes):
        skin_set(name, value, index == last)
    verify = dict(values)
    if applied is not None:
        verify[APPLIED] = applied
    if any(skin_get(name) != value for name, value in verify.items()):
        raise ConfigError('Kodi did not save the Starlight Home settings.')


def dumps(doc):
    return json.dumps(doc, separators=(',', ':'), sort_keys=True, ensure_ascii=True)


def slot_count(value):
    return type(value) is int and 0 < value < 100


def adapter_path(path):
    if urlsplit(valid_path(path)).netloc != 'skin.starlight':
        raise ConfigError('That path is not allowed.')
    return path


def manifest_error(reason):
    return ConfigError('The skin file configuration.json is not valid: %s.' % reason)


def string_id(value, floor):
    return type(value) is int and value >= floor


def manifest_adapter(row, seen):
    if not isinstance(row, dict) or set(row) != set(ADAPTER_FIELDS):
        raise manifest_error('an adapter has unexpected fields')
    ident = row['id']
    if not isinstance(ident, str) or not ID.fullmatch(ident) or ident in seen:
        raise manifest_error('an adapter has a bad or repeated id')
    seen.add(ident)
    if not string_id(row['label'], 1) or not string_id(row['label_prefix'], 0):
        raise manifest_error('adapter %s has a bad label number' % ident)
    requires = row['requires']
    if not isinstance(requires, str) or requires and not ADDON.fullmatch(requires):
        raise manifest_error('adapter %s has a bad required add-on' % ident)
    if not one_of(row['target'], MEDIA.values()):
        raise manifest_error('adapter %s has an unknown target' % ident)
    try:
        adapter_path(row['path'])
        for name in ('feature', 'tiles'):
            if not isinstance(row[name], str):
                raise ConfigError('That path is not allowed.')
            if row[name]:
                adapter_path(row[name])
    except ConfigError as error:
        raise manifest_error('adapter %s has a bad path' % ident) from error
    if bool(row['feature']) != bool(row['tiles']):
        raise manifest_error('adapter %s needs both feature and tiles paths' % ident)
    return row


def file_identity(path):
    """(mtime_ns, size, inode) of a file, or None when the file is absent."""
    try:
        stat = os.stat(str(path))
    except OSError:
        return None
    return [stat.st_mtime_ns, stat.st_size, stat.st_ino]


def manifest_path():
    return Path(xbmcvfs.translatePath(MANIFEST))


# The last valid manifest: (file identity, slots, adapter rows). A changed file is parsed again.
_manifest = None


def manifest():
    """Validated slots and adapter rows from the skin manifest. One parser serves every caller."""
    global _manifest
    require_skin()
    path = manifest_path()
    identity = file_identity(path)
    if identity is not None and _manifest is not None and _manifest[0] == identity:
        return _manifest[1], _manifest[2]
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise manifest_error('the file is missing or damaged') from error
    if (not isinstance(data, dict) or set(data) != {'v', 'hub_slots', 'widget_slots', 'adapters'}
            or type(data['v']) is not int or data['v'] != 2):
        raise manifest_error('the version or the fields are not supported')
    if not slot_count(data['hub_slots']) or not slot_count(data['widget_slots']) or not isinstance(data['adapters'], list):
        raise manifest_error('the slot counts or the adapter list are bad')
    seen = set()
    rows = [manifest_adapter(row, seen) for row in data['adapters']]
    _manifest = identity, (data['hub_slots'], data['widget_slots']), rows
    return _manifest[1], rows


def manifest_slots():
    """Hub and widget slot counts only, with no add-on checks or label lookups."""
    return manifest()[0]


def skin_config():
    """Hub and widget slots plus the available adapters by id, from the skin manifest. An adapter
    whose required add-on is missing or disabled is left out."""
    slots, rows = manifest()
    adapters = {}
    for row in rows:
        if row['requires'] and not xbmc.getCondVisibility('System.AddonIsEnabled(%s)' % row['requires']):
            continue
        prefix = xbmc.getLocalizedString(row['label_prefix']) if row['label_prefix'] else ''
        prefix = prefix + ' \u00b7 ' if prefix else ''
        adapters[row['id']] = {'label': prefix + (xbmc.getLocalizedString(row['label']) or row['id']),
                               'path': row['path'], 'target': row['target'],
                               'feature': row['feature'], 'tiles': row['tiles']}
    return slots, adapters


def capacity():
    return manifest_slots()


def registry():
    return skin_config()[1]


def icons():
    folder = xbmcvfs.translatePath('special://skin/media/icons/')
    names = (name[:-4] for name in xbmcvfs.listdir(folder)[1] if name.endswith('.png'))
    return sorted(name for name in names if ICON.fullmatch(name))


def native_board_url(part, media, path):
    return 'plugin://skin.starlight/?source=native&part=%s&media=%s&path=%s' % (
        part, media, url_quote(path, safe=''))


def board_capable(source, adapters):
    if source['kind'] == 'adapter':
        adapter = adapters.get(source['id'])
        return bool(adapter and adapter['feature'] and adapter['tiles'])
    return True


def widget_state(widget, adapters):
    source = widget['source']
    if source['kind'] == 'adapter' and source['id'] not in adapters:
        return 'unavailable'
    if widget['layout'] == 'board' and source['kind'] == 'adapter' and not board_capable(source, adapters):
        return 'unsupported'
    return 'ready'


# Model

def default_config():
    """A new document. Old layout choices from the four fixed rows carry over."""
    doc = {'v': 1, 'rev': 0, 'hubs': [], 'widgets': []}
    for ident, number, fallback, icon, action in DEFAULT_CONFIG['hubs']:
        doc['hubs'].append({'id': ident, 'enabled': True, 'label': xbmc.getLocalizedString(number) or fallback,
                            'icon': icon, 'action': dict(action), 'subs': []})
    for ident, number, fallback, shape, layout in DEFAULT_CONFIG['widgets']:
        old = skin_get(LEGACY[ident]) if ident in LEGACY else ''
        if old in SHAPES:
            shape, layout = old, 'row'
        elif old in LAYOUTS:
            layout = old
        source = ({'kind': 'native', 'path': 'pvr://channels/tv/All channels/?view=lastplayed', 'media': 'tv'}
                  if ident == 'livetv' else {'kind': 'adapter', 'id': ident})
        doc['widgets'].append({'id': ident, 'enabled': True, 'title': xbmc.getLocalizedString(number) or fallback,
                               'source': source, 'shape': shape, 'layout': layout})
    return doc


def read():
    raw = read_raw()
    return parse(raw) if raw is not None else None


def shown(entries, slots):
    return [entry for entry in entries if entry['enabled']][:slots]


def has_room(entries, slots):
    return sum(entry['enabled'] for entry in entries) < slots


def find(entries, ident):
    for entry in entries:
        if entry['id'] == ident:
            return entry
    raise Gone('That item was removed.')


def move(entries, ident, step):
    index = entries.index(find(entries, ident))
    if 0 <= index + step < len(entries):
        entries[index], entries[index + step] = entries[index + step], entries[index]


def new_id(entries):
    used = {entry['id'] for entry in entries}
    while True:
        ident = uuid.uuid4().hex[:8]
        if ident not in used:
            return ident


def widget_fields(widget, adapters):
    """Slot fields. Unavailable and unsupported records keep their identity and project no paths."""
    state = widget_state(widget, adapters)
    fields = {'Id': widget['id'], 'Title': widget['title'], 'Shape': widget['shape'],
              'Layout': widget['layout'], 'State': state}
    if state != 'ready':
        return fields
    source = widget['source']
    if source['kind'] == 'adapter':
        adapter = adapters[source['id']]
        fields.update(Path=adapter['path'], Target=adapter['target'], FeaturePath=adapter['feature'],
                      TilesPath=adapter['tiles'], BoardMode='adapter')
    else:
        fields.update(Path=source['path'], Target=MEDIA[source['media']], BoardMode='native')
        if widget['layout'] == 'board':
            fields.update(FeaturePath=native_board_url('feature', source['media'], source['path']),
                          TilesPath=native_board_url('tiles', source['media'], source['path']))
    return fields


def derive(doc, adapters, hub_slots, widget_slots):
    keys_ = {}
    for number, hub in enumerate(shown(doc['hubs'], hub_slots), 1):
        values = (hub['id'], hub['label'], hub['icon'])
        keys_.update({'Hub.%d.%s' % (number, name): value for name, value in zip(HUB_FIELDS, values)})
    for number, widget in enumerate(shown(doc['widgets'], widget_slots), 1):
        fields = widget_fields(widget, adapters)
        keys_.update({'Home.Widget.%d.%s' % (number, name): fields.get(name, '') for name in WIDGET_FIELDS})
    return keys_


def slot_keys(hub_slots, widget_slots):
    return (['Hub.%d.%s' % (number, name) for number in range(1, hub_slots + 1) for name in HUB_FIELDS]
            + ['Home.Widget.%d.%s' % (number, name) for number in range(1, widget_slots + 1) for name in WIDGET_FIELDS])


# Storage

@contextmanager
def locked():
    path = Path(xbmcvfs.translatePath('special://temp/')) / 'starlight-config.db'
    database = None
    try:
        database = sqlite3.connect(str(path), timeout=LOCK_TIMEOUT, isolation_level=None)
        database.execute('BEGIN IMMEDIATE')
    except sqlite3.Error as error:
        if database:
            database.close()
        raise ConfigError('Another Starlight settings change is running. Try again.') from error
    try:
        yield
    finally:
        database.close()


_reload = False


def mark_reload(structural):
    """Remember that Home needs new controls. Over another window the skin rebuilds them when Home opens."""
    global _reload
    if structural and xbmc.getCondVisibility('Window.IsActive(home)'):
        _reload = True


def cancel_reload():
    """Cancel the Home reload after a successful navigation request."""
    global _reload
    _reload = False


def flush():
    """Reload once after the command, while Starlight Home remains active."""
    global _reload
    if _reload:
        _reload = False
        if xbmc.getSkinDir() == SKIN and xbmc.getCondVisibility('Window.IsActive(home)'):
            xbmc.executebuiltin('ReloadSkin()')


def publish(doc, adapters, slots):
    """Write every changed key with stock builtins, Applied last. Returns True when Home needs new controls."""
    want = derive(doc, adapters, *slots)
    values = {name: want.get(name, '') for name in slot_keys(*slots)}
    values.update({APPLIED: str(doc['rev']), STATUS: 'ready'})
    values.update(dict.fromkeys(LEGACY.values(), ''))
    values = {name: value for name, value in values.items() if skin_get(name) != value}
    if not values:
        return False
    structural = not skin_get(APPLIED) or any(
        name.startswith('Home.Widget.') and name.rsplit('.', 1)[1] in STRUCTURE for name in values)
    skin_set_many(values, applied=str(doc['rev']))
    return structural


def widget_layouts(doc):
    # Sources hold only strings, so a shallow copy is a snapshot that an edit cannot change.
    return {widget['id']: (widget['layout'], dict(widget['source'])) for widget in doc['widgets']}


def reject_new_boards(doc, before, adapters):
    """A Board that already existed stays stored and projects as unsupported. A new one must work."""
    for widget in doc['widgets']:
        key = (widget['layout'], widget['source'])
        if widget['layout'] == 'board' and before.get(widget['id']) != key and not board_capable(widget['source'], adapters):
            raise ConfigError('Board needs a source with Board support. Choose Row or Hero.')


def commit(edit):
    """Apply one stable-id edit to the latest document. Lookups and dialogs happen before this call."""
    require_skin()
    slots, adapters = skin_config()
    with locked():
        doc = read() or default_config()
        before, boards = icon_set(doc), widget_layouts(doc)
        edit(doc)
        doc['rev'] += 1
        serialized = dumps(doc)
        try:
            validate(json.loads(serialized))
        except ConfigError:
            raise
        except (ValueError, TypeError, KeyError) as error:
            raise ConfigError('That change is not valid.') from error
        added = icon_set(doc) - before
        # List the skin icons only when the edit adds an icon name.
        if added and not added <= set(icons()):
            raise ConfigError('That icon is not in the skin.')
        reject_new_boards(doc, boards, adapters)
        write_atomic(config_path(), serialized)
        structural = publish(doc, adapters, slots)
        remember('ok')
    mark_reload(structural)
    return doc


ADDON_XML = Path(__file__).resolve().parents[2] / 'addon.xml'
# The installed script.starlight version, read once per process. Kodi restarts the service after an
# update, and every RunScript starts a new process, so a process never sees an older version.
_version = None


def version():
    global _version
    if _version is None:
        match = re.search(r'<addon\b[^>]*\bversion="([^"]+)"', ADDON_XML.read_text(encoding='utf-8')
                          if ADDON_XML.is_file() else '')
        _version = match[1] if match else ''
    return _version


def signature():
    """The state a healthy projection depends on: the script.starlight version, home.json and
    manifest identity, Applied, Status, and the enabled state of each add-on that an adapter
    requires. The version makes an update in the same Kodi session project Home again."""
    rows = manifest()[1]
    requires = sorted({row['requires'] for row in rows if row['requires']})
    return [version(), file_identity(config_path()), file_identity(manifest_path()), skin_get(APPLIED),
            skin_get(STATUS), [[name, xbmc.getCondVisibility('System.AddonIsEnabled(%s)' % name)] for name in requires]]


def remember(result):
    home().setProperty(SIGNATURE, json.dumps({'state': signature(), 'result': result}))


def unchanged():
    """The result of the last repair when no signature input changed since, else None."""
    try:
        saved = json.loads(home().getProperty(SIGNATURE) or 'null')
    except ValueError:
        return None
    if isinstance(saved, dict) and saved.get('result') in ('ok', 'damaged') and saved.get('state') == signature():
        return saved['result']
    return None


def repair():
    """Build or rebuild the skin strings. A damaged file is kept and reported, never replaced.

    An unchanged Home returns at once: no file read, no lock and no skin string scan.
    """
    require_skin()
    result = unchanged()
    if result:
        return result
    slots, adapters = skin_config()
    with locked():
        raw = read_raw()
        if raw is not None:
            try:
                doc = parse(raw)
            except Malformed:
                changed = {name: value for name, value in {APPLIED: '', STATUS: 'damaged'}.items()
                           if skin_get(name) != value}
                if changed:
                    if APPLIED in changed:
                        skin_set(APPLIED, '')
                    if STATUS in changed:
                        skin_set(STATUS, 'damaged')
                    if any(skin_get(name) != value for name, value in changed.items()):
                        raise ConfigError('Kodi did not save the Starlight Home settings.')
                remember('damaged')
                return 'damaged'
        else:
            doc = default_config()
            doc['rev'] = 1
            write_atomic(config_path(), dumps(doc))
        structural = publish(doc, adapters, slots)
        remember('ok')
    mark_reload(structural)
    return 'ok'


def reset(raw):
    """Replace the damaged file the user confirmed with defaults. The old file stays in home.json.rejected."""
    require_skin()
    slots, adapters = skin_config()
    with locked():
        current = read_raw()
        if current is None or current != raw:
            raise ConfigError('The Home settings changed. Nothing was reset.')
        old_bytes = config_path().read_bytes()
        doc = default_config()
        doc['rev'] = 1
        write_atomic(rejected_path(), old_bytes)
        write_atomic(config_path(), dumps(doc))
        structural = publish(doc, adapters, slots)
        remember('ok')
    mark_reload(structural)


# Opening

def active_hub(ident):
    """Resolve the identity captured at click time after any incomplete save is repaired."""
    hub_slots = capacity()[0]
    doc = read()
    if doc is not None and skin_get(APPLIED) == str(doc['rev']):
        # A healthy projection needs no lock. A commit clears Applied before the commit projects.
        return find(shown(doc['hubs'], hub_slots), ident)
    repair()
    with locked():
        require_skin()
        doc = read()
        if doc is None or skin_get(APPLIED) != str(doc['rev']):
            raise ConfigError('Starlight Home changes are incomplete.')
        return find(shown(doc['hubs'], hub_slots), ident)


def check_library_item(kind, ident):
    key, method = KINDS[kind]
    try:
        rpc(method, **{key: ident})
    except RpcError as error:
        raise ConfigError('That library item is unavailable.') from error


def activate(action):
    action = valid_action(action)
    kind = action['t']
    if kind == 'window':
        xbmc.executebuiltin('ActivateWindow(' + PAGES[action['w']] + ')')
        if action['w'] != 'home':
            cancel_reload()
    elif kind == 'path':
        rpc('GUI.ActivateWindow', window=action['w'], parameters=[action['p'], 'return'])
        cancel_reload()
    elif kind == 'media' and 'p' in action:
        rpc('Player.Open', item={'file': action['p']})
    elif kind == 'media':
        rpc('Player.Open', item={KINDS[action['k']][0]: action['i']}, options={'resume': True})
    else:
        rpc('Addons.ExecuteAddon', addonid=action['i'])


def covered(action):
    """The window names that show a hub action. The Live TV page and the tvchannels window cover every native PVR page."""
    token = action['w']
    if action['t'] == 'window':
        return (PAGES[token],) + (PVR if token == 'livetv' else ())
    return PVR if token == 'tvchannels' else (token,)


def hub_for(hubs, folder):
    """The hub that owns the page in view. A Starlight page, or the longest matching folder, wins. Without
    either, the one hub whose media window is open owns the page; two such hubs leave the page unmarked.
    Fixed pages keep their native identity."""
    best, size, media = None, 0, []
    seen = {}

    def active(name):
        if name not in seen:
            seen[name] = xbmc.getCondVisibility('Window.IsActive(%s)' % name)
        return seen[name]
    for hub in hubs:
        action = hub['action']
        if action['t'] not in ('window', 'path') or action['t'] == 'window' and action['w'] in FIXED_PAGES:
            continue
        if not any(active(name) for name in covered(action)):
            continue
        score = 1 if action['t'] == 'window' else len(action['p']) + 1 if folder.startswith(action['p']) else 0
        if score > size:
            best, size = hub, score
        elif not score:
            media.append(hub)
    return best or (media[0] if len(media) == 1 else None)
