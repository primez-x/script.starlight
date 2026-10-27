"""Native editors, source chooser, and pins for the Starlight Home configuration."""
import re

import xbmc
import xbmcgui

from . import config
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
    'widget': lambda entry: [('Hide' if entry['enabled'] else 'Show'), 'Title', 'Source', 'Shape',
                             'Layout', 'Move up', 'Move down', 'Remove'],
}
DEFAULT_ICON = 'more'
NO_ROOM = 'There is no room. Hide another one first.'


def notify(message):
    xbmcgui.Dialog().notification('Starlight', message, time=4000, sound=False)


def select(heading, rows):
    return xbmcgui.Dialog().select(heading, rows)


def ask(heading, current=''):
    return xbmcgui.Dialog().input(heading, current, type=xbmcgui.INPUT_ALPHANUM).strip()


def soft(call, *args):
    """Turn a user-facing failure into a notice. Damaged data goes up to the repair flow."""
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
    try:
        soft(call, *args)
    except config.Malformed:
        repair()


def attempt(edit):
    return soft(config.commit, edit) is not None


def view():
    return config.read() or config.default_config()


def entry_rows(entries, slots, name):
    shown = config.shown(entries, slots)
    return [entry[name] + ('' if entry['enabled'] and entry in shown else
                           ' (hidden)' if not entry['enabled'] else ' (no room)') for entry in entries]


def toggle(entries, ident, slots):
    entry = config.find(entries, ident)
    if not entry['enabled'] and not config.has_room(entries, slots):
        raise config.ConfigError(NO_ROOM)
    entry['enabled'] = not entry['enabled']


def remove(entries, ident):
    entries.remove(config.find(entries, ident))


# Repair

def repair():
    if config.repair() == 'rejected' and xbmcgui.Dialog().yesno(
            'Starlight', 'The Home settings are damaged. Reset them to the defaults? The damaged text stays saved.'):
        config.repair(reset_raw=config.rejected())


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


def board_ok(source, adapters):
    if source['kind'] == 'adapter':
        adapter = adapters.get(source['id'])
        return bool(adapter and adapter['feature'] and adapter['tiles'])
    return xbmc.getCondVisibility('System.HasCoreFeature(contentoffset)')


def pick_layout(widget):
    adapters = config.registry()
    layouts = [('Row', 'row')] + ([('Board', 'board')] if board_ok(widget['source'], adapters) else []) + [('Hero', 'hero')]
    index = select('Layout', [name for name, value in layouts])
    return layouts[index][1] if index >= 0 else None


def change_source(locate):
    picked = choose('widget')
    if not picked:
        return
    adapters = config.registry()
    entry = current(locate)
    if entry is None:
        raise config.Gone('That item was removed.')
    compatible = board_ok(picked['source'], adapters)
    layout = None
    if entry['layout'] == 'board' and not compatible:
        notify('Choose Row or Hero for this source. Board needs an updated Kodi build.')
        layout = pick_layout(dict(entry, source=picked['source']))
        if layout is None:
            return

    def edit(doc):
        widget = config.find(*locate(doc))
        if widget['layout'] == 'board' and not compatible and layout is None:
            raise config.ConfigError('Choose a compatible layout before changing this source.')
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


def widgets():
    slots = config.capacity()[1]
    while True:
        doc = view()
        index = select('Widgets', entry_rows(doc['widgets'], slots, 'title') + ['Add widget'])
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
        raise ValueError('Use a Starlight hub id.')
    return ident


def open_hub(args):
    config.activate(config.active_hub(id_of(args))['action'])


def open_submenu(args):
    ident = id_of(args)
    hub = config.active_hub(ident)
    if not hub['subs']:
        notify('This hub has no submenu entries.')
        return
    index = select(hub['label'], [sub['label'] for sub in hub['subs']])
    if index >= 0:
        sub_id = hub['subs'][index]['id']
        current_hub = config.active_hub(ident)
        config.activate(config.find(current_hub['subs'], sub_id)['action'])


# Pins

def subject(item):
    """Path, folder flag, label, library kind, and library id of a list item."""
    tag = item.getVideoInfoTag()
    kind, ident = tag.getMediaType(), tag.getDbId()
    if not kind:
        tag = item.getMusicInfoTag()
        kind, ident = tag.getMediaType(), tag.getDbId()
    return item.getPath(), item.isFolder(), item.getLabel().strip(), kind, ident


def focused():
    info = xbmc.getInfoLabel
    ident = info('ListItem.DBID')
    return (info('ListItem.FileNameAndPath') or info('ListItem.FolderPath'),
            xbmc.getCondVisibility('ListItem.IsFolder'), info('ListItem.Label').strip(),
            info('ListItem.DBType'), int(ident) if ident.isdigit() else 0)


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
    config.require_skin()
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
    guard(pin_subject, *subject(item))


def run(command, args):
    config.require_skin()
    if set(args) - ({'id'} if command in ('config.open', 'config.submenu') else set()):
        raise ValueError('This Starlight command takes no extra arguments.')
    if command == 'config.repair':
        repair()
    elif command == 'config.hubs':
        guard(hubs)
    elif command == 'config.widgets':
        guard(widgets)
    elif command == 'config.pin':
        guard(pin_subject, *focused())
    elif command == 'config.open':
        open_hub(args)
    elif command == 'config.submenu':
        open_submenu(args)
    else:
        raise ValueError('Unknown Starlight command.')
