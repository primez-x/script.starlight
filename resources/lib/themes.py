"""Apply native 4-stop skin colours, manage Manual palettes, and sync the visualiser."""
import json
import os
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from .kodi import RpcError, home, publish, rpc

PREFIX = 'Starlight.Theme.'
PICKER = PREFIX + 'Picker.'
CUSTOM = PREFIX + 'Custom.'
CUSTOM_SETTING = 'Custom'
DEFAULT_STOPS = ('080C14', '111923', 'F5C27A', 'F5C27A')
DEFAULT = {
    'id': 'event-horizon',
    'name': 'Event Horizon',
    'group': 'single',
    'setting': 'SKINDEFAULT',
    'stops': list(DEFAULT_STOPS),
    'roles': {
        'stop_1': '080C14', 'stop_2': '111923', 'stop_3': 'F5C27A', 'stop_4': 'F5C27A',
        'accent': 'F5C27A', 'accent_2': 'F5C27A', 'focus_glow': 'F5C27A', 'backdrop_tint': '111923',
    },
}

SLOT_LABELS = {
    1: 'Base (Deep)',
    2: 'Secondary (Mid)',
    3: 'Accent (Primary)',
    4: 'Peak (Glow)',
}

CURATED_SWATCHES = {
    1: (
        ('Obsidian', '0A0A12'), ('Midnight Navy', '0B0B1E'), ('Deep Indigo', '1C023E'),
        ('Deep Plum', '14002E'), ('Abyssal Blue', '03045E'), ('Deep Navy', '0D1B4C'),
        ('Space Dark', '0A0D14'), ('Forest Void', '04140F'), ('Deep Emerald', '024516'),
        ('Deep Teal', '015C88'), ('Carbon', '0B0B0B'), ('Crimson', '5A0104'),
        ('Burnt Sienna', '691502'), ('Vermilion', 'FE4801'), ('Cobalt', '4250D8'),
        ('Royal Sky', '2A5CE6'), ('Plum Orchid', '704495'), ('Twilight Blue', '2B3378'),
        ('Lavender', 'A18CD1'), ('Dusty Mauve', '9D8189'),
    ),
    2: (
        ('Neon Violet', '7C3AED'), ('Electric Violet', '6D4CE8'), ('Royal Indigo', '3A2A8C'),
        ('Royal Purple', '5A189A'), ('Deep Violet', '6307AD'), ('Magenta', 'FE2785'),
        ('Scarlet', 'FE0102'), ('Tangerine', 'FB6001'), ('Amber', 'FEA403'),
        ('Ocean Blue', '0077B6'), ('Cerulean', '0278C2'), ('Azure', '4096E4'),
        ('Periwinkle', '5B83EB'), ('Deep Cobalt', '0C3A78'), ('Turquoise', '06D4CB'),
        ('Seafoam', '02C4A1'), ('Deep Pine', '0B3D2E'), ('Dark Moss', '1C2A06'),
        ('Cotton Pink', 'FBC2EB'), ('Rosewater', 'F4ACB7'),
    ),
    3: (
        ('Event Horizon Gold', 'F5C27A'), ('Hot Pink', 'EC4899'), ('Rose Pink', 'E0577E'),
        ('Coral Pink', 'FE687D'), ('Coral', 'FF7A59'), ('Vibrant Orange', 'FF6D00'),
        ('Flame Orange', 'FD9503'), ('Marigold', 'FDAE01'), ('Solar Gold', 'FECA2B'),
        ('Acid Lime', 'C9F31D'), ('Absinthe Lime', 'D1E77D'), ('Lemon Mist', 'F0FEA6'),
        ('Mint Emerald', '2DD4A3'), ('Cerulean', '00B4D8'), ('Sky Cyan', '91E0F7'),
        ('Horizon Blue', '2F8FD8'), ('Soft Blue', '8EAAF0'), ('Electric Purple', '8327EA'),
        ('Blush Coral', 'FF9A9E'), ('Silver Mist', 'CDD7E0'),
    ),
    4: (
        ('Electric Cyan', '22D3EE'), ('Ice Cyan', 'CAF0F8'), ('Mint Frost', 'E6FFF7'),
        ('Pure White', 'FFFFFF'), ('Hot Magenta', 'E551C2'), ('Pink Orchid', 'FDA5F0'),
        ('Lilac', 'F0C0FD'), ('Pastel Rose', 'F6CCE9'), ('Warm Peach', 'FFC58F'),
        ('Soft Apricot', 'FFD29D'), ('Warm Sand', 'EFC794'), ('Solar Yellow', 'FFD60A'),
        ('Electric Yellow', 'FFED03'), ('Cream Gold', 'FEDB91'), ('Chartreuse', 'F6FFD9'),
        ('Ivory', 'F8FAEE'), ('Warm Pearl', 'FDE9D6'), ('Peach Cream', 'FAD0C4'),
        ('Shell Cream', 'FFE5D9'), ('Cool Pearl', 'CFD1DD'),
    ),
}

VISUALISER_MODES = (
    ('palette', '0', 'Skin palette (4-stop)'),
    ('mono', '1', 'Silver monochrome'),
    ('accent', '2', 'Single accent'),
)


def _hex_to_rgb(value):
    return tuple(int(value[n:n + 2], 16) for n in (0, 2, 4))


def _rgb_to_hex(rgb):
    return ''.join(f'{max(0, min(255, round(channel))):02X}' for channel in rgb)


def _blend(first, second, weight):
    return tuple(a * (1.0 - weight) + b * weight for a, b in zip(first, second))


def _luma(rgb):
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0


def _scale_peak(rgb, target_peak, floor=5):
    peak = max(rgb)
    if peak < 1:
        return (floor, floor, floor)
    factor = target_peak / peak
    return tuple(max(floor, min(255, channel * factor)) for channel in rgb)


def _lift_luma(rgb, min_luma):
    current = _luma(rgb)
    if current >= min_luma:
        return rgb
    peak = max(rgb)
    if peak < 1:
        value = min_luma * 255.0
        return (value, value, value)
    gain = min(max(peak, 240.0) / peak, min_luma / max(current, 0.01))
    scaled = tuple(min(255.0, channel * gain) for channel in rgb)
    if _luma(scaled) >= min_luma:
        return scaled
    weight = min(0.55, (min_luma - _luma(scaled)) / max(0.01, 1.0 - _luma(scaled)))
    return _blend(scaled, (244.0, 247.0, 251.0), weight)


def derive_custom_colors(stops):
    """Derive neutral dark-glass primaries with 4-stop accents from four 6-digit hex stops."""
    s1, s2, s3, s4 = (str(value).strip().lstrip('#').upper() for value in stops)
    r1, r2, r3, r4 = (_hex_to_rgb(s) for s in (s1, s2, s3, s4))
    base_hue = _blend(r1, r2, 0.35) if max(r1) < 28 else r1
    surface_rgb = _blend((12, 14, 19), _scale_peak(base_hue, 24, floor=8), 0.22)
    backdrop_rgb = _blend((18, 22, 30), _scale_peak(base_hue, 44, floor=12), 0.35)
    void_rgb = _blend((5, 7, 11), _scale_peak(base_hue, 12, floor=4), 0.18)
    accent_rgb = _lift_luma(r3, 0.28)
    accent2_rgb = _lift_luma(r2, 0.24)
    glow_rgb = _lift_luma(r4, 0.32)
    wash1_rgb = _blend((24, 28, 38), _scale_peak(base_hue, 88, floor=18), 0.48)
    frost_rgb = (244, 247, 251)
    mist_rgb = _blend((176, 185, 198), glow_rgb, 0.06)
    backdrop2_rgb = _blend(backdrop_rgb, accent2_rgb, 0.18)
    roles = {
        'stop_1': s1,
        'stop_2': s2,
        'stop_3': s3,
        'stop_4': s4,
        'accent': _rgb_to_hex(accent_rgb),
        'accent_2': _rgb_to_hex(accent2_rgb),
        'highlight': 'F4F7FB',
        'text': _rgb_to_hex(frost_rgb),
        'text_muted': _rgb_to_hex(mist_rgb),
        'surface': _rgb_to_hex(surface_rgb),
        'void': _rgb_to_hex(void_rgb),
        'backdrop_tint': _rgb_to_hex(backdrop_rgb),
        'backdrop_tint_2': _rgb_to_hex(backdrop2_rgb),
        'wash_1': _rgb_to_hex(wash1_rgb),
        'wash_2': _rgb_to_hex(accent2_rgb),
        'progress': _rgb_to_hex(accent_rgb),
        'focus_glow': _rgb_to_hex(glow_rgb),
        'success': 'A9D9B2',
        'warning': 'F4D28A',
        'danger': 'FFB4A8',
    }
    result = {key: 'FF' + value for key, value in roles.items()}
    for name, role, alpha in (
        ('frost', 'text', 'FF'),
        ('mist', 'text_muted', 'FF'),
        ('gold', 'accent', 'FF'),
        ('frost_fill', 'highlight', '29'),
        ('frost_dim', 'text', '4D'),
        ('hairline', 'highlight', '14'),
        ('selected_hairline', 'highlight', '29'),
        ('glass_base', 'surface', '6B'),
        ('glass_panel_base', 'surface', 'E0'),
        ('glass_rail_base', 'surface', '75'),
        ('shadow_dark', 'void', 'FF'),
        ('shadow_soft', 'void', '88'),
    ):
        result[name] = alpha + roles[role]
    focus_btn_hex = _rgb_to_hex(_blend(accent_rgb, (244, 247, 251), 0.45))
    glass_btn_hex = _rgb_to_hex(_blend(surface_rgb, (244, 247, 251), 0.10))
    result.update(
        focus_btn='FF' + focus_btn_hex,
        glass_btn='D4' + glass_btn_hex,
        theme_wash='40' + roles['wash_1'],
        theme_wash_2='1C' + roles['wash_2'],
        theme_wash_3='16' + roles['accent'],
    )
    return result, roles


def _valid_hex(value):
    cleaned = str(value or '').strip().lstrip('#').upper()
    return cleaned if re.fullmatch(r'[0-9A-F]{6}', cleaned) else None


def _profile_dir(addon_id):
    return Path(xbmcvfs.translatePath(f'special://profile/addon_data/{addon_id}/'))


def _custom_path():
    return _profile_dir('script.starlight') / 'custom-theme.json'


def custom_signature():
    """Identity of custom-theme.json: (mtime_ns, size, inode), or None when the file is absent."""
    try:
        stat = _custom_path().stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def load_custom_stops():
    path = _custom_path()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        stops = data.get('stops')
        if isinstance(stops, list) and len(stops) == 4:
            cleaned = [_valid_hex(item) for item in stops]
            if all(cleaned):
                return cleaned
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return list(DEFAULT_STOPS)


def save_custom_stops(stops):
    cleaned = [_valid_hex(item) for item in stops]
    if len(cleaned) != 4 or not all(cleaned):
        raise ValueError('Enter four valid 6-digit hex colours.')
    path = _custom_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'stops': cleaned}, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return cleaned


def project_custom_strings(stops, window=None):
    """Publish derived Manual ARGB values and hex_1..hex_4 as Starlight.Theme.Custom.* Home properties.

    Window properties change in memory. Skin strings would rewrite guisettings.xml once per key.
    """
    window = window or home()
    argb, _ = derive_custom_colors(stops)
    values = dict(argb)
    values.update((f'hex_{idx}', stop) for idx, stop in enumerate(stops, 1))
    for key, value in values.items():
        if window.getProperty(CUSTOM + key) != value:
            window.setProperty(CUSTOM + key, value)


def persist_custom_strings(stops):
    """Write the Manual colours to Skin.String(Theme.Custom.*), the skin's boot fallback.

    Startup and the first Home frames draw before the service publishes the Home properties.
    Each changed key rewrites guisettings.xml, so only a committed edit or a stale fallback writes.
    """
    argb, _ = derive_custom_colors(stops)
    values = dict(argb)
    values.update((f'hex_{idx}', stop) for idx, stop in enumerate(stops, 1))
    for key, value in values.items():
        if xbmc.getInfoLabel(f'Skin.String(Theme.Custom.{key})') != value:
            xbmc.executebuiltin(f'Skin.SetString(Theme.Custom.{key},{value})')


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


def current(rows, value=None, stops=None):
    """The active theme row. Callers that already read the setting or Manual stops pass them in."""
    if value is None:
        value = xbmc.getInfoLabel('Skin.CurrentColourTheme')
    if value == CUSTOM_SETTING:
        stops = list(stops) if stops else load_custom_stops()
        _, roles = derive_custom_colors(stops)
        return {
            'id': 'custom',
            'name': 'Manual',
            'group': 'manual',
            'setting': CUSTOM_SETTING,
            'stops': stops,
            'roles': roles,
        }
    return next((row for row in rows if row['setting'] == value), DEFAULT)


# Parsed palettes by theme identity. A skin reload clears the cache through Starlight.Theme.Refresh.
_palettes = {}


FALLBACK_PALETTE = (DEFAULT_STOPS, DEFAULT['roles']['accent'], DEFAULT['roles']['accent_2'],
                    DEFAULT['roles']['focus_glow'], DEFAULT['roles']['backdrop_tint'])


def palette_info(theme):
    """Return (stops4, accent, accent2, focus_glow, backdrop_tint) as 6-digit uppercase hex.

    A failed read returns FALLBACK_PALETTE, which is never cached.
    """
    if theme.get('setting') == CUSTOM_SETTING:
        stops = tuple(theme.get('stops') or load_custom_stops())
        key = (CUSTOM_SETTING, stops)
    else:
        raw_stops = theme.get('stops')
        key = (theme['setting'], theme['name'], tuple(raw_stops) if isinstance(raw_stops, list) else None)
    if key not in _palettes:
        palette = _parse_palette(theme)
        if palette is None:
            # Keep the fallback out of the cache, so the next call reads the skin file again.
            return FALLBACK_PALETTE
        _palettes[key] = palette
    return _palettes[key]


def _parse_palette(theme):
    if theme.get('setting') == CUSTOM_SETTING:
        stops = theme.get('stops') or load_custom_stops()
        _, roles = derive_custom_colors(stops)
        return tuple(stops), roles['accent'], roles['accent_2'], roles['focus_glow'], roles['backdrop_tint']
    filename = 'defaults' if theme['setting'] == 'SKINDEFAULT' else theme['name']
    try:
        values = {node.get('name'): node.text for node in
                  ET.fromstring(read('colors/' + filename + '.xml')).iter('color')}
        accent = values['accent'][-6:].upper()
        accent2 = values['accent_2'][-6:].upper()
        glow = values.get('focus_glow', values['accent_2'])[-6:].upper()
        backdrop = values.get('backdrop_tint', '111923')[-6:].upper()
        raw_stops = theme.get('stops')
        if isinstance(raw_stops, list) and len(raw_stops) == 4 and all(_valid_hex(s) for s in raw_stops):
            stops = tuple(s.upper() for s in raw_stops)
        else:
            stops = tuple(values.get(f'stop_{n}', fallback)[-6:].upper()
                          for n, fallback in ((1, backdrop), (2, accent2), (3, accent), (4, glow)))
        if all(re.fullmatch(r'[0-9A-F]{6}', v) for v in (*stops, accent, accent2, glow, backdrop)):
            return stops, accent, accent2, glow, backdrop
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, ET.ParseError):
        pass
    return None


def accents(theme):
    _, accent, accent2, _, _ = palette_info(theme)
    return accent, accent2


def _visualiser_mode_index():
    mode = (xbmc.getInfoLabel('Skin.String(Visualiser.ColorMode)') or '').strip().lower()
    for key, idx, _ in VISUALISER_MODES:
        if mode == key:
            return idx
    return '0'


def write_visualiser_palette(stops, mode_idx):
    """Write live 4-stop palette file so visualization.starlight updates without Kodi restart."""
    try:
        vis_dir = _profile_dir('visualization.starlight')
        vis_dir.mkdir(parents=True, exist_ok=True)
        target = vis_dir / 'palette.txt'
        tmp = vis_dir / 'palette.tmp'
        payload = ' '.join((*stops, str(mode_idx))) + '\n'
        if target.is_file():
            try:
                if target.read_text(encoding='utf-8') == payload:
                    return
            except OSError:
                pass
        tmp.write_text(payload, encoding='utf-8')
        os.replace(tmp, target)
    except OSError:
        pass


def sync_screensaver(accent, accent2):
    """Write the theme colours into the hidden settings that screensaver.starlight reads at each start."""
    addon = xbmcaddon.Addon('screensaver.starlight')
    for key, value in (('theme_accent', accent), ('theme_accent2', accent2)):
        try:
            if addon.getSetting(key) != value:
                addon.setSetting(key, value)
        except RuntimeError:
            pass


def sync_visualiser(theme, palette=None, mode_idx=None):
    """Write palette.txt and the visualiser settings. A caller with a computed palette passes the palette."""
    stops, accent, accent2, _, _ = palette or palette_info(theme)
    if mode_idx is None:
        mode_idx = _visualiser_mode_index()
    write_visualiser_palette(stops, mode_idx)
    if xbmc.getCondVisibility('System.HasAddon(visualization.starlight)'):
        addon = xbmcaddon.Addon('visualization.starlight')
        updates = (
            ('theme_accent', accent),
            ('theme_accent2', accent2),
            ('theme_stop1', stops[0]),
            ('theme_stop2', stops[1]),
            ('theme_stop3', stops[2]),
            ('theme_stop4', stops[3]),
            ('color_mode', mode_idx),
        )
        for key, value in updates:
            try:
                if addon.getSetting(key) != value:
                    addon.setSetting(key, value)
            except RuntimeError:
                pass


def _group_control(group):
    return {'single': 619, 'multi': 620, 'palettes': 621, 'manual': 622}.get(group, 619)


def apply(name):
    rows = catalog()
    if name in (CUSTOM_SETTING, 'Manual'):
        stops = load_custom_stops()
        project_custom_strings(stops)
        theme = {
            'id': 'custom',
            'name': 'Manual',
            'group': 'manual',
            'setting': CUSTOM_SETTING,
            'stops': stops,
        }
    else:
        theme = next((row for row in rows if row['name'] == name), None)
        if theme is None:
            raise ValueError('Choose a listed colour theme.')
    selected = rpc('Settings.GetSettingValue', setting='lookandfeel.skincolors')['value']
    if selected == theme['setting']:
        if theme['setting'] == CUSTOM_SETTING:
            sync_visualiser(theme)
        return
    window = home()
    from_picker = xbmc.getCondVisibility('Window.IsActive(11108)')
    if from_picker:
        group_name = theme['group']
        if group_name != 'manual':
            group = [row for row in rows if row['group'] == group_name]
            index = group.index(theme)
            ctrl = _group_control(group_name)
            try:
                cursor = int(xbmc.getInfoLabel(f'Container({ctrl}).Position'))
            except ValueError:
                cursor = index
            publish(window, PICKER + 'Offset', max(0, min(max(0, len(group) - 8), index - cursor)))
        else:
            publish(window, PICKER + 'Offset', 0)
        publish(window, PICKER + 'Group', group_name)
        publish(window, PICKER + 'Pending', theme['name'])
    publish(window, PREFIX + 'Refresh', '')
    try:
        if rpc('Settings.SetSettingValue', setting='lookandfeel.skincolors', value=theme['setting']) is not True:
            raise RpcError('Settings.SetSettingValue')
        if rpc('Settings.GetSettingValue', setting='lookandfeel.skincolors').get('value') != theme['setting']:
            raise RpcError('Settings.GetSettingValue')
    except (RpcError, KeyError, TypeError):
        publish(window, PICKER + 'Pending', '')
        raise


def _wait_for_visible(control):
    monitor = xbmc.Monitor()
    for _ in range(25):
        if xbmc.getCondVisibility(f'Control.IsVisible({control})'):
            return True
        if not xbmc.getCondVisibility('Window.IsActive(11108)') or monitor.waitForAbort(0.02):
            return False
    return xbmc.getCondVisibility(f'Control.IsVisible({control})')


def restore():
    rows = catalog()
    theme = current(rows)
    window = home()
    if theme['setting'] == CUSTOM_SETTING:
        project_custom_strings(theme['stops'], window)
    previous_group = window.getProperty(PICKER + 'Group') or 'single'
    if theme['group'] == 'manual':
        publish(window, PICKER + 'Group', 'manual')
        if previous_group == 'manual' or _wait_for_visible(630):
            xbmc.executebuiltin('SetFocus(630)')
        publish(window, PICKER + 'Pending', '')
        return
    group = [row for row in rows if row['group'] == theme['group']]
    if not group or theme not in group:
        return
    index = group.index(theme)
    offset = 0
    if window.getProperty(PICKER + 'Pending') == theme['name']:
        try:
            offset = int(window.getProperty(PICKER + 'Offset') or 0)
        except ValueError:
            pass
    offset = max(0, min(max(0, len(group) - 8), index, offset))
    publish(window, PICKER + 'Group', theme['group'])
    control = _group_control(theme['group'])
    if previous_group == theme['group'] or _wait_for_visible(control):
        # Kodi preserves the current page when the selected row remains on that page.
        # Reset the page, select the saved page end, then select the applied row.
        for position in (0, min(len(group) - 1, offset + 7), index):
            xbmc.executebuiltin(f'SetFocus({control},{position},absolute)')
    publish(window, PICKER + 'Pending', '')


def edit_manual_slot(args):
    try:
        slot = int(args.get('slot', ''))
    except ValueError as exc:
        raise ValueError('Choose a colour slot from 1 to 4.') from exc
    if slot not in SLOT_LABELS:
        raise ValueError('Choose a colour slot from 1 to 4.')
    stops = load_custom_stops()
    current_hex = stops[slot - 1]
    swatches = CURATED_SWATCHES[slot]
    options = [f'Enter hex code… (current #{current_hex})'] + [
        f'[COLOR FF{hex_code}]■[/COLOR]  {label}  (#{hex_code})' for label, hex_code in swatches
    ]
    dialog = xbmcgui.Dialog()
    choice = dialog.select(f'{SLOT_LABELS[slot]} colour', options)
    if choice < 0:
        return
    if choice == 0:
        entered = dialog.input(f'{SLOT_LABELS[slot]} hex (RRGGBB)', defaultt=current_hex)
        if not entered:
            return
        chosen = _valid_hex(entered)
        if not chosen:
            raise ValueError('Enter a 6-digit hex colour such as EC4899.')
    else:
        chosen = swatches[choice - 1][1]
    stops[slot - 1] = chosen
    save_custom_stops(stops)
    window = home()
    project_custom_strings(stops, window)
    persist_custom_strings(stops)
    publish(window, PREFIX + 'Refresh', 'true')
    if xbmc.getInfoLabel('Skin.CurrentColourTheme') == CUSTOM_SETTING:
        # The Manual theme needs no catalog rows.
        sync_visualiser(current((), CUSTOM_SETTING, stops))


def copy_from_preset():
    rows = catalog()
    if not rows:
        raise ValueError('No preset themes are available.')
    options = [
        f"{row['name']}  ({' · '.join('#' + s for s in row.get('stops', DEFAULT_STOPS))})"
        for row in rows
    ]
    choice = xbmcgui.Dialog().select('Copy 4 colours from preset', options)
    if choice < 0:
        return
    chosen = rows[choice]
    stops = save_custom_stops(chosen.get('stops') or DEFAULT_STOPS)
    window = home()
    project_custom_strings(stops, window)
    persist_custom_strings(stops)
    publish(window, PREFIX + 'Refresh', 'true')
    if xbmc.getInfoLabel('Skin.CurrentColourTheme') == CUSTOM_SETTING:
        sync_visualiser(current(rows, CUSTOM_SETTING, stops))


def select_visualiser_mode():
    options = [label for _, _, label in VISUALISER_MODES]
    choice = xbmcgui.Dialog().select('Visualiser colour', options)
    if choice < 0:
        return
    key, idx, _ = VISUALISER_MODES[choice]
    xbmc.executebuiltin(f'Skin.SetString(Visualiser.ColorMode,{key})')
    theme = current(catalog())
    stops, _, _, _, _ = palette_info(theme)
    write_visualiser_palette(stops, idx)
    if xbmc.getCondVisibility('System.HasAddon(visualization.starlight)'):
        try:
            addon = xbmcaddon.Addon('visualization.starlight')
            if addon.getSetting('color_mode') != idx:
                addon.setSetting('color_mode', idx)
        except RuntimeError:
            pass
    publish(home(), PREFIX + 'Refresh', 'true')


class ThemeService:
    """Publish theme properties and sync the visualiser when the theme state changes.

    refresh() runs on every service tick. A steady state costs a few in-memory label and property
    reads: no file, XML or JSON reads and no property writes. The service checks custom-theme.json
    on a slow FALLBACK cadence, and at once after Starlight.Theme.Refresh or a forced refresh.
    """
    FALLBACK = 2.0

    def __init__(self):
        self.window = home()
        self.rows = catalog()
        self.sent = self.key = self.name = None
        self.custom = self.stops = None
        self.checked = 0.0
        if xbmc.getSkinDir() == 'skin.starlight':
            # Manual preview and the Manual theme read these properties from the first frame.
            # The skin strings carry the next boot; a release before 2.3.0 left them stale.
            persist_custom_strings(self.custom_stops())

    def custom_stops(self):
        """Reproject the Manual properties after a custom-theme.json change or a property loss."""
        signature = custom_signature()
        if (signature != self.custom or not self.stops
                or self.window.getProperty(CUSTOM + 'hex_1') != self.stops[0]):
            self.stops = load_custom_stops()
            project_custom_strings(self.stops, self.window)
            self.custom = signature
        return self.stops

    def refresh(self, force=False):
        if xbmc.getSkinDir() != 'skin.starlight':
            self.sent = self.key = None
            return
        window = self.window
        loaded = force or window.getProperty(PREFIX + 'Refresh') == 'true'
        if loaded:
            publish(window, PREFIX + 'Refresh', '')
            self.rows = catalog()
            _palettes.clear()
        now = time.monotonic()
        if loaded or now >= self.checked + self.FALLBACK:
            self.checked = now
            self.custom_stops()
        setting = xbmc.getInfoLabel('Skin.CurrentColourTheme')
        mode_idx = _visualiser_mode_index()
        installed = xbmc.getCondVisibility('System.HasAddon(visualization.starlight)')
        saver = xbmc.getCondVisibility('System.HasAddon(screensaver.starlight)')
        key = (setting, self.custom if setting == CUSTOM_SETTING else None, mode_idx, installed, saver)
        if not loaded and key == self.key and window.getProperty(PREFIX + 'Name') == self.name:
            return
        theme = current(self.rows, setting, self.stops)
        palette = palette_info(theme)
        stops, accent, accent2, glow, backdrop = palette
        state = (theme['setting'], stops, mode_idx, installed, saver)
        changed = loaded or self.sent != state or window.getProperty(PREFIX + 'Name') != theme['name']
        if changed:
            for name, value in (
                ('Name', theme['name']),
                ('Accent', accent),
                ('Accent2', accent2),
                ('FocusGlow', glow),
                ('Backdrop', backdrop),
                ('Stop1', stops[0]),
                ('Stop2', stops[1]),
                ('Stop3', stops[2]),
                ('Stop4', stops[3]),
            ):
                publish(window, PREFIX + name, value)
        # Reopen the Theme Picker before the slower visualiser setting writes.
        if loaded and window.getProperty(PICKER + 'Pending') == theme['name']:
            xbmc.executebuiltin('ActivateWindow(11108)')
        if changed:
            if saver:
                sync_screensaver(accent, accent2)
            write_visualiser_palette(stops, mode_idx)
            if installed:
                try:
                    sync_visualiser(theme, palette, mode_idx)
                except RuntimeError:
                    self.sent = self.key = None
                    return
            self.sent = state
        # A fallback palette leaves the key unset, so the next tick reads the skin file again.
        self.key = None if palette is FALLBACK_PALETTE else key
        self.name = theme['name']
