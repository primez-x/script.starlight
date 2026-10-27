"""Native editors, hub opening, source chooser, and pins for the Starlight Home configuration."""
import re

import xbmc
import xbmcgui

from . import config, kodi
from .kodi import RpcError, rpc

PAGE_NAMES = (('Search', 'search'), ('Home', 'home'), ('Discover', 'discover'),
              ('Live TV', 'livetv'), ('Settings', 'settings'))
SHAPE_NAMES = (('Poster', 'poster'), ('Landscape', 'landscape'), ('Square', 'square'))
SHAPE_FOR = {'video': 'poster', 'music': 'square', 'tv': 'landscape'}
BROWSE = (('Video library', 'videodb://', 'video'), ('Music library', 'musicdb://', 'music'),
          ('Video playlists', 'special://videoplaylists/', 'video'),
          ('Music playlists', 'special://musicplaylists/', 'music'),
          ('Video add-ons', 'addons://sources/video/', 'video'),
          ('Music add-ons', 'addons://sources/audio/', 'music'), ('Live TV', 'pvr://channels/tv/', 'tv'))
RPC_MEDIA = {'video': 'video', 'music': 'music', 'tv': 'video'}
WINDOW_FOR = {'video': 'videos', 'music': 'music', 'tv': 'tvchannels'}
KNOWN = (('videodb://', 'video'), ('musicdb://', 'music'), ('library://video/', 'video'),
         ('library://music/', 'music'), ('special://videoplaylists/', 'video'),
         ('special://musicplaylists/', 'music'), ('special://profile/playlists/video/', 'video'),
         ('special://profile/playlists/music/', 'music'), ('pvr://', 'tv'))
MENUS = {
    'hub': lambda entry: [('Hide' if entry['enabled'] else 'Show'), 'Name', 'Icon', 'Action',
                          'Move up', 'Move down', 'Submenu', 'Remove'],
    'sub': lambda entry: ['Name', 'Icon', 'Action', 'Move up', 'Move down', 'Remove'],
    'widget': lambda entry: [('Hide' if entry['enabled'] else 'Show'), 'Title', 'Source']
    + (['Shape'] if entry['layout'] == 'row' else []) + ['Layout', 'Move up', 'Move down', 'Remove'],
}
COMMANDS = {'config.repair': (), 'config.reset': (), 'config.hubs': (), 'config.widgets': ('id',),
            'config.open': ('id',), 'config.focus': ()}
DEFAULT_ICON = 'more'
NO_ROOM = 'There is no room. Hide another one first.'


def notify(message):
    xbmcgui.Dialog().notification('Starlight', message, time=4000, sound=False)


def select(heading, rows, details=False):
    if details:
        return xbmcgui.Dialog().select(heading, rows, useDetails=True)
    return xbmcgui.Dialog().select(heading, rows)


def ask(heading, current=''):
    return xbmcgui.Dialog().input(heading, current, type=xbmcgui.INPUT_ALPHANUM).strip()


def soft(call, *args):
    """Turn a user-facing failure into a notice. Damaged data goes up to guard."""
    try:
        return call(*args)
    except config.Malformed:
        raise
    except config.ConfigError as error:
        notify(str(error))
    except RpcError:
        notify('The requested data is unavailable.')
    return None


def guard(call, *args):
    """Run an editor. Damaged settings are kept and marked, never replaced or prompted for."""
    try:
        soft(call, *args)
    except config.Malformed:
        soft(config.repair)
        notify('The Home settings are damaged. Open Home to reset them.')


def attempt(edit):
    return soft(config.commit, edit) is not None


def view():
    return config.read() or config.default_config()


def entry_rows(entries, slots, name, states=None):
    shown = config.shown(entries, slots)
    states = states or {}

    def note(entry):
        if not entry['enabled']:
            return ' (hidden)'
        if entry not in shown:
            return ' (no room)'
        state = states.get(entry['id'], 'ready')
        return '' if state == 'ready' else ' (%s)' % state
    return [entry[name] + note(entry) for entry in entries]


def toggle(entries, ident, slots):
    entry = config.find(entries, ident)
    if not entry['enabled'] and not config.has_room(entries, slots):
        raise config.ConfigError(NO_ROOM)
    entry['enabled'] = not entry['enabled']


def remove(entries, ident):
    entries.remove(config.find(entries, ident))


# Reset

def reset():
    """Explicit reset of damaged settings. The exact text on screen is checked again before replacement."""
    raw = config.skin_get(config.CONFIG)
    try:
        config.parse(raw)
        damaged = False
    except config.Malformed:
        damaged = bool(raw)
    if not damaged:
        notify('The Home settings are not damaged.')
    elif xbmcgui.Dialog().yesno('Starlight', 'Reset the Home settings to the defaults? The damaged text stays saved.'):
        soft(config.reset, raw)


# Source chooser

def folder_result(path, label, media, want):
    if want == 'widget':
        return {'label': label, 'media': media, 'source': {'kind': 'native', 'path': path, 'media': media}}
    return {'label': label, 'action': {'t': 'path', 'w': WINDOW_FOR[media], 'p': path}}


def file_result(path, label):
    return {'label': label, 'action': {'t': 'media', 'p': path}}


def usable(path):
    try:
        config.valid_path(path)
    except config.ConfigError:
        return False
    return True


def listing(path, media, want):
    rows = rpc('Files.GetDirectory', directory=path, media=RPC_MEDIA[media],
               properties=['title']).get('files', [])
    found = []
    for row in rows:
        file, label = row.get('file', ''), str(row.get('label') or '').strip()
        folder = row.get('filetype') == 'directory'
        playlist = file.lower().split('?', 1)[0].endswith(('.xsp', '.m3u', '.m3u8', '.pls'))
        if label and usable(file) and (folder or playlist or want == 'action'):
            found.append((label, file, folder or playlist and want == 'widget'))
    return found


def browse(path, label, media, want):
    """Pick a folder or file below path. Back returns None to the caller's level."""
    try:
        rows = listing(path, media, want)
    except RpcError:
        notify('This source is unavailable.')
        return None
    here = ['Use this folder'] if usable(path) else []
    while True:
        index = select(label, here + [row[0] for row in rows])
        if index < 0:
            return None
        if index < len(here):
            return folder_result(path, label, media, want)
        name, file, folder = rows[index - len(here)]
        if not folder:
            return file_result(file, name)
        playlist = file.lower().split('?', 1)[0].endswith(('.xsp', '.m3u', '.m3u8', '.pls'))
        picked = folder_result(file, name, media, want) if playlist and want == 'widget' else browse(file, name, media, want)
        if picked:
            return picked


def pick_adapter():
    try:
        adapters = config.registry()
    except config.ConfigError as error:
        notify(str(error))
        return None
    names = sorted(adapters, key=lambda ident: adapters[ident]['label'].casefold())
    if not names:
        notify('No Starlight sources are available.')
        return None
    index = select('Starlight sources', [adapters[ident]['label'] for ident in names])
    if index < 0:
        return None
    adapter = adapters[names[index]]
    media = {value: key for key, value in config.MEDIA.items()}[adapter['target']]
    return {'label': adapter['label'], 'media': media, 'source': {'kind': 'adapter', 'id': names[index]}}


def pick_favourite(want):
    """Typed favourites only. The stored command string is never read or run."""
    rows = rpc('Favourites.GetFavourites', properties=['path', 'window', 'windowparameter']).get('favourites', [])
    found = [('All favourites', folder_result('favourites://', 'Favourites', 'video', want))] if want == 'widget' else []
    for row in rows:
        label = str(row.get('title') or '').strip()
        if row.get('type') == 'window' and row.get('window') in WINDOW_FOR.values() and usable(row.get('windowparameter')):
            media = {window: media for media, window in WINDOW_FOR.items()}[row['window']]
            found.append((label, folder_result(row['windowparameter'], label, media, want)))
        elif row.get('type') == 'media' and want == 'action' and usable(row.get('path')):
            found.append((label, file_result(row['path'], label)))
    found = [pair for pair in found if pair[0]]
    if not found:
        notify('There are no usable favourites.')
        return None
    index = select('Favourites', [label for label, result in found])
    return found[index][1] if index >= 0 else None


def choose(want):
    """Browse for a widget source ('widget') or a hub action ('action'). Returns None on Back."""
    roots = [('Starlight sources', None, None)] if want == 'widget' else []
    roots += list(BROWSE) + [('Favourites', None, None)]
    while True:
        index = select('Choose source', [root[0] for root in roots])
        if index < 0:
            return None
        label, path, media = roots[index]
        try:
            if label == 'Starlight sources':
                picked = pick_adapter()
            elif label == 'Favourites':
                picked = pick_favourite(want)
            else:
                picked = browse(path, label, media, want)
        except RpcError:
            notify('This source is unavailable.')
            continue
        if picked:
            return picked


def choose_addon():
    rows = rpc('Addons.GetAddons', type='xbmc.addon.executable', enabled=True, properties=['name']).get('addons', [])
    rows = [row for row in rows if row.get('name') and isinstance(row.get('addonid'), str)]
    if not rows:
        notify('No program add-ons are installed.')
        return None
    index = select('Add-on', [row['name'] for row in rows])
    return {'t': 'addon', 'i': rows[index]['addonid']} if index >= 0 else None


def choose_action():
    while True:
        index = select('Action', ['Starlight page', 'Folder or file', 'Program add-on'])
        if index < 0:
            return None
        if index == 0:
            page = select('Page', [name for name, ident in PAGE_NAMES])
            if page >= 0:
                return {'t': 'window', 'w': PAGE_NAMES[page][1]}
        elif index == 1:
            picked = choose('action')
            if picked:
                return picked['action']
        else:
            try:
                picked = choose_addon()
            except RpcError:
                notify('The requested data is unavailable.')
                continue
            if picked:
                return picked


def choose_icon():
    names = config.icons()
    index = select('Icon', names)
    return names[index] if index >= 0 else None


# Editors

def current(locate):
    try:
        entries, ident = locate(view())
        return config.find(entries, ident)
    except config.Gone:
        return None


def append_sub(hub_id, label, action, icon):
    def add(doc):
        subs = config.find(doc['hubs'], hub_id)['subs']
        subs.append({'id': config.new_id(subs), 'label': label, 'icon': icon, 'action': action})
    return attempt(add)


def pick_shape():
    index = select('Shape', [name for name, value in SHAPE_NAMES])
    return SHAPE_NAMES[index][1] if index >= 0 else None


def pick_layout(widget):
    board = config.board_capable(widget['source'], config.available_adapters())
    layouts = [('Row', 'row')] + ([('Board', 'board')] if board else []) + [('Hero', 'hero')]
    index = select('Layout', [name for name, value in layouts])
    return layouts[index][1] if index >= 0 else None


def change_source(locate):
    picked = choose('widget')
    if not picked:
        return
    entry = current(locate)
    if entry is None:
        raise config.Gone('That item was removed.')
    layout = None
    if entry['layout'] == 'board' and not config.board_capable(picked['source'], config.available_adapters()):
        notify('Board is not available for this source. Choose Row or Hero.')
        layout = pick_layout(dict(entry, source=picked['source']))
        if layout is None:
            return

    def edit(doc):
        widget = config.find(*locate(doc))
        widget['source'] = picked['source']
        if layout is not None:
            widget['layout'] = layout
    attempt(edit)


def handle(name, entry, kind, locate, slots):
    """Run one menu choice. Returns 'removed' after a confirmed removal."""
    field = 'title' if kind == 'widget' else 'label'
    update = lambda **values: attempt(lambda doc: config.find(*locate(doc)).update(values))
    if name in ('Hide', 'Show'):
        attempt(lambda doc: toggle(*locate(doc), slots))
    elif name in ('Name', 'Title'):
        label = ask(name, entry[field])
        if label:
            update(**{field: label})
    elif name == 'Icon':
        icon = choose_icon()
        if icon:
            update(icon=icon)
    elif name == 'Action':
        action = choose_action()
        if action:
            update(action=action)
    elif name == 'Source':
        change_source(locate)
    elif name == 'Shape':
        shape = pick_shape()
        if shape:
            update(shape=shape)
    elif name == 'Layout':
        layout = pick_layout(entry)
        if layout:
            update(layout=layout)
    elif name in ('Move up', 'Move down'):
        attempt(lambda doc: config.move(*locate(doc), -1 if name == 'Move up' else 1))
    elif name == 'Submenu':
        submenu_editor(entry['id'])
    elif name == 'Remove' and xbmcgui.Dialog().yesno('Starlight', 'Remove ' + entry[field] + '?'):
        if attempt(lambda doc: remove(*locate(doc))):
            return 'removed'
    return None


def entry_menu(kind, locate, slots=0):
    """One hub, submenu entry, or widget. Each edit names the entry by stable id."""
    first = True
    while True:
        entry = current(locate)
        if entry is None:
            # A failed edit already reported the removal.
            if first:
                notify('That item was removed.')
            return
        first = False
        rows = MENUS[kind](entry)
        index = select(entry['title' if kind == 'widget' else 'label'], rows)
        if index < 0 or soft(handle, rows[index], entry, kind, locate, slots) == 'removed':
            return


def hubs():
    slots = config.capacity()[0]
    while True:
        doc = view()
        index = select('Hubs', entry_rows(doc['hubs'], slots, 'label') + ['Add hub'])
        if index < 0:
            return
        if index < len(doc['hubs']):
            ident = doc['hubs'][index]['id']
            entry_menu('hub', lambda doc: (doc['hubs'], ident), slots)
        elif not config.has_room(doc['hubs'], slots):
            notify(NO_ROOM)
        else:
            add_hub(slots)


def add_hub(slots):
    label = ask('Name')
    action = label and choose_action()
    icon = action and choose_icon()
    if not icon:
        return

    def add(doc):
        if not config.has_room(doc['hubs'], slots):
            raise config.ConfigError(NO_ROOM)
        doc['hubs'].append({'id': config.new_id(doc['hubs']), 'enabled': True, 'label': label,
                            'icon': icon, 'action': action, 'subs': []})
    attempt(add)


def submenu_editor(hub_id):
    while True:
        hub = current(lambda doc: (doc['hubs'], hub_id))
        if hub is None:
            notify('That item was removed.')
            return
        index = select('Submenu', [sub['label'] for sub in hub['subs']] + ['Add entry'])
        if index < 0:
            return
        if index < len(hub['subs']):
            sub_id = hub['subs'][index]['id']
            entry_menu('sub', lambda doc: (config.find(doc['hubs'], hub_id)['subs'], sub_id))
            continue
        label = ask('Name')
        action = label and choose_action()
        icon = action and choose_icon()
        if icon:
            append_sub(hub_id, label, action, icon)


def widgets(ident=None):
    slots = config.capacity()[1]
    if ident:
        entry_menu('widget', lambda doc: (doc['widgets'], ident), slots)
        return
    while True:
        doc = view()
        adapters = config.available_adapters()
        states = {widget['id']: config.widget_state(widget, adapters) for widget in doc['widgets']}
        index = select('Widgets', entry_rows(doc['widgets'], slots, 'title', states) + ['Add widget'])
        if index < 0:
            return
        if index < len(doc['widgets']):
            ident = doc['widgets'][index]['id']
            entry_menu('widget', lambda doc: (doc['widgets'], ident), slots)
        elif not config.has_room(doc['widgets'], slots):
            notify(NO_ROOM)
        else:
            add_widget(slots)


def append_widget(slots, title, source, media):
    def add(doc):
        if not config.has_room(doc['widgets'], slots):
            raise config.ConfigError(NO_ROOM)
        doc['widgets'].append({'id': config.new_id(doc['widgets']), 'enabled': True, 'title': title,
                               'source': source, 'shape': SHAPE_FOR[media], 'layout': 'row'})
    return attempt(add)


def add_widget(slots):
    picked = choose('widget')
    title = picked and ask('Title', picked['label'])
    if title:
        append_widget(slots, title, picked['source'], picked['media'])


# Opening hubs

def id_of(args):
    ident = args.get('id', '')
    if not config.ID.fullmatch(ident):
        raise ValueError('Use a Starlight id.')
    return ident


def mark_hub(role, ident):
    window = kodi.home()
    kodi.publish(window, config.HUB, role)
    kodi.publish(window, config.HUB_ID, ident)


def go(hub_id, action):
    """Open an action for a configured hub. Fixed pages keep their identity. A failed open restores the old one."""
    if action['t'] == 'window' and action['w'] in config.FIXED_PAGES:
        return config.activate(action)
    window = kodi.home()
    previous = window.getProperty(config.HUB), window.getProperty(config.HUB_ID)
    mark_hub('custom', hub_id)
    try:
        config.activate(action)
    except BaseException:
        mark_hub(*previous)
        raise


def menu_item(label, icon):
    item = xbmcgui.ListItem(label)
    path = 'special://skin/media/icons/%s.png' % icon
    item.setArt({'icon': path, 'thumb': path})
    return item


def open_hub(args):
    """Open the hub action, or a native menu: the hub first, then the submenu entries."""
    ident = id_of(args)
    hub = config.active_hub(ident)
    if not hub['subs']:
        return go(ident, hub['action'])
    rows = [menu_item('Open ' + hub['label'], hub['icon'])] + [menu_item(sub['label'], sub['icon']) for sub in hub['subs']]
    index = select(hub['label'], rows, details=True)
    if index < 0:
        return None
    sub_id = hub['subs'][index - 1]['id'] if index else None
    latest = config.active_hub(ident)
    return go(ident, config.find(latest['subs'], sub_id)['action'] if sub_id else latest['action'])


def focus():
    """Mark the configured hub for a native page that opened directly. A valid custom hub and the
    Settings identity stay."""
    window = kodi.home()
    role, current_id = window.getProperty(config.HUB), window.getProperty(config.HUB_ID)
    if role not in ('', 'home', 'search', 'custom'):
        return
    try:
        slots = config.capacity()[0]
        doc = config.read()
    except config.ConfigError:
        return
    if doc is None or config.skin_get(config.APPLIED) != str(doc['rev']):
        return
    shown = config.shown(doc['hubs'], slots)
    if role == 'custom' and any(hub['id'] == current_id for hub in shown):
        return
    hub = config.hub_for(shown, xbmc.getInfoLabel('Container.FolderPath'))
    if hub:
        mark_hub('custom', hub['id'])


# Pins

def subject(item):
    """Path, folder flag, label, library kind, and library id of a list item."""
    tag = item.getVideoInfoTag()
    kind, ident = tag.getMediaType(), tag.getDbId()
    if not kind:
        tag = item.getMusicInfoTag()
        kind, ident = tag.getMediaType(), tag.getDbId()
    return item.getPath(), item.isFolder(), item.getLabel().strip(), kind, ident


def folder_media(path):
    for prefix, media in KNOWN:
        if path.startswith(prefix):
            return media
    for window, media in (('videos', 'video'), ('music', 'music')):
        if xbmc.getCondVisibility('Window.IsActive(' + window + ')'):
            return media
    index = select('Media type', ['Video', 'Music'])
    return ('video', 'music')[index] if index >= 0 else None


def default_icon():
    names = config.icons()
    if not names:
        raise config.ConfigError('The skin has no icons.')
    return DEFAULT_ICON if DEFAULT_ICON in names else names[0]


def pin_to_hub(label, action):
    hubs_ = [hub for hub in view()['hubs'] if hub['enabled']]
    if not hubs_:
        notify('Add a hub first.')
        return
    index = select('Pin to hub', [hub['label'] for hub in hubs_])
    if index >= 0:
        append_sub(hubs_[index]['id'], label, action, default_icon())


def pin_subject(path, folder, label, kind, ident):
    config.require_batch()
    label = (label or 'Pinned item')[:60]
    if not folder:
        # A file or episode becomes a typed shortcut, never a directory source.
        if kind in config.KINDS and ident > 0:
            config.check_library_item(kind, ident)
            pin_to_hub(label, {'t': 'media', 'k': kind, 'i': ident})
        else:
            pin_to_hub(label, {'t': 'media', 'p': config.valid_path(path)})
        return
    config.valid_path(path)
    destinations = ['Home widget', 'Hub submenu']
    index = select('Pin to Starlight', destinations)
    media = folder_media(path) if index >= 0 else None
    if media is None:
        return
    if index == 0:
        append_widget(config.capacity()[1], label, {'kind': 'native', 'path': path, 'media': media}, media)
    else:
        pin_to_hub(label, {'t': 'path', 'w': WINDOW_FOR[media], 'p': path})


def pin(item):
    try:
        guard(pin_subject, *subject(item))
    finally:
        config.flush()


def run(command, args):
    config.require_skin()
    if command not in COMMANDS:
        raise ValueError('Unknown Starlight command.')
    if set(args) - set(COMMANDS[command]):
        raise ValueError('This Starlight command takes no extra arguments.')
    try:
        if command == 'config.open':
            open_hub(args)
        elif command == 'config.focus':
            focus()
        else:
            config.require_batch()
            if command == 'config.repair':
                config.repair()
            elif command == 'config.reset':
                reset()
            elif command == 'config.hubs':
                guard(hubs)
            else:
                guard(widgets, id_of(args) if args else None)
    finally:
        config.flush()
