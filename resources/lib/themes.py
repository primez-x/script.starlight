"""Apply native skin colours and publish the active palette after each skin load."""
import json
import re
import xml.etree.ElementTree as ET

import xbmc
import xbmcaddon
import xbmcvfs

from .kodi import RpcError, home, publish, rpc

PREFIX = 'Starlight.Theme.'
PICKER = PREFIX + 'Picker.'
DEFAULT = {'id': 'event-horizon', 'name': 'Event Horizon', 'group': 'single',
           'setting': 'SKINDEFAULT', 'roles': {'accent': 'F5C27A', 'accent_2': 'F5C27A'}}


def read(path):
    stream = xbmcvfs.File('special://skin/' + path)
    try:
        return stream.read()
    finally:
        stream.close()


def catalog():
    try:
        rows = json.loads(read('resources/themes.json'))['themes']
        return [row for row in rows if re.fullmatch(r'[A-Za-z ]+', row['name'])
                and re.fullmatch(r'[a-z-]+', row['id'])
                and row['setting'] == ('SKINDEFAULT' if row['id'] == 'event-horizon' else row['name'])]
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return []


def current(rows):
    value = xbmc.getInfoLabel('Skin.CurrentColourTheme')
    return next((row for row in rows if row['setting'] == value), DEFAULT)


def accents(theme):
    filename = 'defaults' if theme['setting'] == 'SKINDEFAULT' else theme['name']
    try:
        values = {node.get('name'): node.text for node in
                  ET.fromstring(read('colors/' + filename + '.xml')).iter('color')}
        result = tuple(values[key][-6:].upper() for key in ('accent', 'accent_2'))
        if all(re.fullmatch(r'[0-9A-F]{6}', value) for value in result):
            return result
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, ET.ParseError):
        pass
    return DEFAULT['roles']['accent'], DEFAULT['roles']['accent_2']


def apply(name):
    rows = catalog()
    theme = next((row for row in rows if row['name'] == name), None)
    if theme is None:
        raise ValueError('Choose a listed colour theme.')
    selected = rpc('Settings.GetSettingValue', setting='lookandfeel.skincolors')['value']
    if selected == theme['setting']:
        return
    window = home()
    from_picker = xbmc.getCondVisibility('Window.IsActive(11108)')
    if from_picker:
        group = [row for row in rows if row['group'] == theme['group']]
        index = group.index(theme)
        try:
            cursor = int(xbmc.getInfoLabel('Container(619).Position' if theme['group'] == 'single'
                                           else 'Container(620).Position'))
        except ValueError:
            cursor = index
        publish(window, PICKER + 'Offset', max(0, min(len(group) - 8, index - cursor)))
        publish(window, PICKER + 'Group', theme['group'])
        publish(window, PICKER + 'Pending', name)
    publish(window, PREFIX + 'Refresh', '')
    try:
        if rpc('Settings.SetSettingValue', setting='lookandfeel.skincolors', value=theme['setting']) is not True:
            raise RpcError('Settings.SetSettingValue')
        if rpc('Settings.GetSettingValue', setting='lookandfeel.skincolors').get('value') != theme['setting']:
            raise RpcError('Settings.GetSettingValue')
    except (RpcError, KeyError, TypeError):
        publish(window, PICKER + 'Pending', '')
        raise


def restore():
    rows = catalog()
    theme = current(rows)
    group = [row for row in rows if row['group'] == theme['group']]
    if not group or theme not in group:
        return
    window = home()
    index = group.index(theme)
    offset = 0
    if window.getProperty(PICKER + 'Pending') == theme['name']:
        try:
            offset = int(window.getProperty(PICKER + 'Offset') or 0)
        except ValueError:
            pass
    offset = max(0, min(max(0, len(group) - 8), index, offset))
    publish(window, PICKER + 'Group', theme['group'])
    control = 619 if theme['group'] == 'single' else 620
    # Kodi preserves the current page when the selected row remains on that page.
    # Reset the page, select the saved page end, then select the applied row.
    for position in (0, min(len(group) - 1, offset + 7), index):
        xbmc.executebuiltin(f'SetFocus({control},{position},absolute)')
    publish(window, PICKER + 'Pending', '')


class ThemeService:
    def __init__(self):
        self.rows = catalog()
        self.sent = None

    def refresh(self):
        if xbmc.getSkinDir() != 'skin.starlight':
            self.sent = None
            return
        window = home()
        loaded = window.getProperty(PREFIX + 'Refresh') == 'true'
        if loaded:
            publish(window, PREFIX + 'Refresh', '')
            self.rows = catalog()
        theme = current(self.rows)
        installed = xbmc.getCondVisibility('System.HasAddon(visualization.starlight)')
        state = (theme['setting'], installed)
        if (loaded or self.sent != state
                or window.getProperty(PREFIX + 'Name') != theme['name']):
            accent, accent2 = accents(theme)
            for key, value in (('Name', theme['name']), ('Accent', accent), ('Accent2', accent2)):
                publish(window, PREFIX + key, value)
            if installed:
                try:
                    addon = xbmcaddon.Addon('visualization.starlight')
                    for key, value in (('theme_accent', accent), ('theme_accent2', accent2)):
                        if addon.getSetting(key) != value:
                            addon.setSetting(key, value)
                except RuntimeError:
                    self.sent = None
                    return
            self.sent = state
        if loaded and window.getProperty(PICKER + 'Pending') == theme['name']:
            xbmc.executebuiltin('ActivateWindow(11108)')
