"""Starlight Home configuration: one document, derived skin strings, one lock.

The document lives in the native Skin.String Starlight.Config. The skin reads only the
derived Hub.N.* and Home.Widget.N.* strings, and only while Starlight.Config.Applied
equals the document revision.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import uuid
from urllib.parse import unquote, urlsplit

import xbmc
import xbmcvfs

from .kodi import RpcError, rpc

CONFIG = 'Starlight.Config'
APPLIED = 'Starlight.Config.Applied'
REJECTED = 'Starlight.Config.Rejected'
ADAPTERS = 'plugin://skin.starlight/?source=adapters'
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
SCHEMES = ('videodb', 'musicdb', 'library', 'plugin', 'pvr', 'special', 'favourites')
SPECIAL = ('videoplaylists', 'musicplaylists', 'profile')
HUB_FIELDS = ('Id', 'Label', 'Icon', 'HasSubs')
WIDGET_FIELDS = ('Id', 'Title', 'Shape', 'Layout', 'Path', 'Target', 'FeaturePath', 'TilesPath', 'BoardMode')
ID = re.compile(r'[a-z0-9]{1,16}')
ICON = re.compile(r'[a-z0-9_]{1,32}')
ADDON = re.compile(r'[A-Za-z0-9_.\-]{1,100}')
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


def text(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 60 or CONTROL.search(value):
        raise ConfigError('Names use 1 to 60 characters.')
    return value


def valid_path(path):
    if (not isinstance(path, str) or not 1 <= len(path) <= 1024 or CONTROL.search(path)):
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
        return validate(json.loads(raw))
    except (ValueError, RecursionError) as error:
        raise Malformed('The Starlight Home settings are damaged.') from error


def icon_set(doc):
    return {entry['icon'] for hub in doc['hubs'] for entry in [hub] + hub['subs']}


# Skin boundary

def require_skin():
    if xbmc.getSkinDir() != 'skin.starlight':
        raise ConfigError('Open Starlight before changing Home.')


def skin_get(name):
    return xbmc.getInfoLabel('Skin.String(' + name + ')')


def quote(value):
    # Kodi SplitParams reverses the escapes from StringUtils::Paramify.
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def skin_set(name, value):
    require_skin()
    if value:
        xbmc.executebuiltin('Skin.SetString(' + name + ',' + quote(value) + ')', True)
    else:
        xbmc.executebuiltin('Skin.Reset(' + name + ')', True)
    if skin_get(name) != value:
        raise ConfigError('Kodi did not save the Starlight Home settings.')


def dumps(doc):
    return json.dumps(doc, separators=(',', ':'), sort_keys=True, ensure_ascii=True)


def rejected():
    return skin_get(REJECTED)


def slot_count(value):
    return type(value) is int and 0 < value < 100


def capacity():
    require_skin()
    path = Path(xbmcvfs.translatePath('special://skin/resources/configuration.json'))
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if data['v'] != 1 or not slot_count(data['hub_slots']) or not slot_count(data['widget_slots']):
            raise ValueError
        return data['hub_slots'], data['widget_slots']
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ConfigError('Starlight Home is not the active skin, or the skin capacity file is bad.') from error


def icons():
    folder = xbmcvfs.translatePath('special://skin/media/icons/')
    names = (name[:-4] for name in xbmcvfs.listdir(folder)[1] if name.endswith('.png'))
    return sorted(name for name in names if ICON.fullmatch(name))


def registry():
    """Starlight adapters by id. Read outside the lock: the skin plugin does the work."""
    try:
        rows = rpc('Files.GetDirectory', directory=ADAPTERS, media='files',
                   properties=['title', 'customproperties']).get('files', [])
    except RpcError as error:
        raise ConfigError('Starlight sources are unavailable.') from error
    adapters = {}
    for row in rows:
        properties = {str(name).casefold(): value for name, value in (row.get('customproperties') or {}).items()}
        try:
            ident = properties['starlight.adapter']
            if not ID.fullmatch(ident) or properties['starlight.target'] not in MEDIA.values():
                continue
            entry = {'label': row.get('label') or ident, 'path': adapter_path(properties['starlight.path']),
                     'target': properties['starlight.target'], 'feature': '', 'tiles': ''}
        except (KeyError, TypeError, ConfigError):
            continue
        try:
            entry['feature'] = adapter_path(properties['starlight.featurepath'])
            entry['tiles'] = adapter_path(properties['starlight.tilespath'])
        except (KeyError, TypeError, ConfigError):
            pass
        adapters[ident] = entry
    return adapters


def adapter_path(path):
    if urlsplit(valid_path(path)).netloc != 'skin.starlight':
        raise ConfigError('That path is not allowed.')
    return path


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
    raw = skin_get(CONFIG)
    return parse(raw) if raw else None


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
    source = widget['source']
    if source['kind'] == 'adapter':
        adapter = adapters.get(source['id'])
        if adapter is None:
            raise ConfigError('A Starlight source is unavailable. Choose another source or hide that widget.')
        path, target, feature, tiles, mode = adapter['path'], adapter['target'], adapter['feature'], adapter['tiles'], 'adapter'
    else:
        path, target, feature, tiles, mode = source['path'], MEDIA[source['media']], '', '', 'native'
    return dict(zip(WIDGET_FIELDS, (widget['id'], widget['title'], widget['shape'], widget['layout'],
                                    path, target, feature, tiles, mode)))


def derive(doc, adapters, hub_slots, widget_slots):
    keys_ = {}
    for number, hub in enumerate(shown(doc['hubs'], hub_slots), 1):
        values = (hub['id'], hub['label'], hub['icon'], 'true' if hub['subs'] else '')
        keys_.update({'Hub.%d.%s' % (number, name): value for name, value in zip(HUB_FIELDS, values)})
    for number, widget in enumerate(shown(doc['widgets'], widget_slots), 1):
        fields = widget_fields(widget, adapters)
        keys_.update({'Home.Widget.%d.%s' % (number, name): fields[name] for name in WIDGET_FIELDS})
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


def publish(doc, adapters, slots, rewrite):
    """Write the derived keys, then Applied. Applied stays empty until every key is read back."""
    want = derive(doc, adapters, *slots)
    changes = [(name, want.get(name, '')) for name in slot_keys(*slots) if skin_get(name) != want.get(name, '')]
    if not rewrite and not changes and skin_get(APPLIED) == str(doc['rev']):
        return False
    if skin_get(APPLIED):
        skin_set(APPLIED, '')
    if rewrite:
        skin_set(CONFIG, dumps(doc))
    for name, value in changes:
        skin_set(name, value)
    skin_set(APPLIED, str(doc['rev']))
    return any(name.startswith('Home.Widget.') and name.rsplit('.', 1)[1] in
               ('Layout', 'Shape', 'BoardMode', 'Target') for name, value in changes)


def drop_legacy():
    for name in LEGACY.values():
        if skin_get(name):
            skin_set(name, '')


def commit(edit):
    """Apply one stable-id edit to the latest document. Lookups and dialogs happen before this call."""
    slots = capacity()
    adapters, names = registry(), set(icons())
    with locked():
        doc = read() or default_config()
        before = icon_set(doc)
        edit(doc)
        doc['rev'] += 1
        try:
            validate(json.loads(dumps(doc)))
        except (ValueError, TypeError, KeyError) as error:
            raise ConfigError('That change is not valid.') from error
        if not icon_set(doc) - before <= names:
            raise ConfigError('That icon is not in the skin.')
        changed_structure = publish(doc, adapters, slots, True)
        drop_legacy()
    if changed_structure:
        xbmc.executebuiltin('ReloadSkin()')
    return doc


def repair(reset_raw=None):
    """Build or rebuild the skin strings. A damaged document is kept and reported, never replaced,
    unless reset_raw equals the stored text the user already saw."""
    slots = capacity()
    adapters = registry()
    with locked():
        raw, fresh = skin_get(CONFIG), False
        if not raw or raw == reset_raw:
            doc, fresh = default_config(), True
            doc['rev'] = 1
        else:
            try:
                doc = parse(raw)
            except Malformed:
                if skin_get(REJECTED) != raw:
                    skin_set(REJECTED, raw)
                if skin_get(APPLIED):
                    skin_set(APPLIED, '')
                return 'rejected'
        first = not skin_get(APPLIED)
        changed_structure = publish(doc, adapters, slots, fresh)
        drop_legacy()
    if (changed_structure and not fresh) or first and xbmc.getCondVisibility('Window.IsActive(home)'):
        xbmc.executebuiltin('ReloadSkin()')
    return 'ok'


# Opening

def active_hub(ident):
    """Resolve the identity captured at click time after any incomplete save is repaired."""
    hub_slots = capacity()[0]
    doc = read()
    if doc is None or skin_get(APPLIED) != str(doc['rev']):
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
    elif kind == 'path':
        rpc('GUI.ActivateWindow', window=action['w'], parameters=[action['p'], 'return'])
    elif kind == 'media':
        rpc('Player.Open', item={'file': action['p']} if 'p' in action else {KINDS[action['k']][0]: action['i']})
    else:
        rpc('Addons.ExecuteAddon', addonid=action['i'])
