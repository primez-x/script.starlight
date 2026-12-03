"""Theme failures: invalid name, RPC rejection, missing catalog or visualiser,
stale properties after reload, duplicate writes, wrong picker group or scroll,
manual slot validation, palette.txt sync, and visualiser colour mode selection.
"""
import importlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from fakes import Kodi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ThemeTests(unittest.TestCase):
    def setUp(self):
        self.kodi = Kodi().install()
        self.tempdir = tempfile.TemporaryDirectory(prefix='starlight-theme-test-')
        self.addCleanup(self.tempdir.cleanup)
        self.profile = Path(self.tempdir.name)
        self.writes = []
        self.saved_settings = {}
        addon = ModuleType('xbmcaddon')

        def make_addon(name):
            def set_setting(key, value):
                self.saved_settings[(name, key)] = value
                self.writes.append((name, key, value))
            return SimpleNamespace(
                setSetting=set_setting,
                getSetting=lambda key: self.saved_settings.get((name, key), ''),
            )

        addon.Addon = make_addon
        vfs = ModuleType('xbmcvfs')
        rows = [{'id': key, 'name': name, 'group': group, 'setting': setting, 'stops': stops}
                for key, name, group, setting, stops in (
                    ('event-horizon', 'Event Horizon', 'single', 'SKINDEFAULT', ['080C14', '111923', 'F5C27A', 'F5C27A']),
                    ('quasar', 'Quasar', 'single', 'Quasar', ['0E0B19', '1B1530', 'C4AEFF', 'C4AEFF']),
                    ('red-giant', 'Red Giant', 'single', 'Red Giant', ['170D11', '2B1719', 'FFAB96', 'FFAB96']),
                    ('pulsar', 'Pulsar', 'single', 'Pulsar', ['07131B', '0D2630', '86DDF4', '86DDF4']),
                    ('blue-supergiant', 'Blue Supergiant', 'single', 'Blue Supergiant', ['090F1C', '101E38', '9CBEFF', '9CBEFF']),
                    ('white-dwarf', 'White Dwarf', 'single', 'White Dwarf', ['0C1118', '17212D', 'DCEBFF', 'DCEBFF']),
                    ('brown-dwarf', 'Brown Dwarf', 'single', 'Brown Dwarf', ['160C14', '291723', 'E6A8CA', 'E6A8CA']),
                    ('solar-flare', 'Solar Flare', 'single', 'Solar Flare', ['170F0A', '2B1C14', 'FFBD86', 'FFBD86']),
                    ('orion', 'Orion', 'multi', 'Orion', ['100D1B', '27172F', 'F3ADD1', '9ADCE8']),
                    ('neon', 'Neon', 'palettes', 'Neon', ['0A0A12', '7C3AED', 'EC4899', '22D3EE']))]
        orion_xml = '<colors><color name="accent">FFF3ADD1</color><color name="accent_2">FF9ADCE8</color><color name="focus_glow">FF9ADCE8</color><color name="backdrop_tint">FF27172F</color></colors>'
        neon_xml = '<colors><color name="accent">FFEC4899</color><color name="accent_2">FF7C3AED</color><color name="focus_glow">FF22D3EE</color><color name="backdrop_tint">FF1D1038</color></colors>'
        default_xml = '<colors><color name="accent">FFF5C27A</color><color name="accent_2">FFF5C27A</color><color name="focus_glow">FFF5C27A</color><color name="backdrop_tint">FF111923</color></colors>'

        def file(name):
            if name.endswith('themes.json'):
                return io.StringIO(json.dumps({'themes': rows}))
            if name.endswith('Orion.xml'):
                return io.StringIO(orion_xml)
            if name.endswith('Neon.xml'):
                return io.StringIO(neon_xml)
            return io.StringIO(default_xml)

        vfs.File = file
        vfs.translatePath = lambda path: str(self.profile / path.removeprefix('special://profile/'))
        self.modules = patch.dict(sys.modules, xbmcaddon=addon, xbmcvfs=vfs)
        self.modules.start()
        self.addCleanup(self.modules.stop)
        for name in list(sys.modules):
            if name.startswith('resources.lib.') or name == 'default':
                del sys.modules[name]
        self.theme = importlib.import_module('resources.lib.themes')
        self.home = self.kodi.window(10000)
        self.kodi.labels['Skin.CurrentColourTheme'] = 'SKINDEFAULT'
        self.kodi.responses['Settings.GetSettingValue'] = lambda p: {'result': {'value': self.kodi.labels['Skin.CurrentColourTheme']}}

        def apply(params):
            self.kodi.labels['Skin.CurrentColourTheme'] = params['value']
            return {'result': True}

        self.kodi.responses['Settings.SetSettingValue'] = apply

    def test_router_accepts_only_one_allowlisted_name(self):
        dispatch = importlib.import_module('default').dispatch
        for name in ('../Quasar', 'Quasar.xml', 'Quasar),ReloadSkin(', ''):
            with self.assertRaises(ValueError):
                dispatch(['theme', name])
        with self.assertRaises(ValueError):
            dispatch(['theme', 'Quasar', 'Orion'])
        self.assertFalse(self.kodi.calls)
        dispatch(['theme', 'Quasar'])
        request = next(row for row in self.kodi.calls if row['method'] == 'Settings.SetSettingValue')
        self.assertEqual(request['params'], {'setting': 'lookandfeel.skincolors', 'value': 'Quasar'})
        self.assertFalse(any('ReloadSkin' in action for action in self.kodi.builtins))

    def test_default_mapping_no_change_and_rpc_rejection(self):
        self.theme.apply('Event Horizon')
        self.assertFalse(any(row['method'] == 'Settings.SetSettingValue' for row in self.kodi.calls))
        self.kodi.responses['Settings.SetSettingValue'] = {'result': False}
        with self.assertRaises(RuntimeError):
            self.theme.apply('Quasar')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Picker.Pending'), '')

    def test_service_publishes_4stop_properties_palette_file_and_guards_optional_visualiser(self):
        service = self.theme.ThemeService()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Name'), 'Event Horizon')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Accent'), 'F5C27A')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Accent2'), 'F5C27A')
        self.assertEqual(self.home.getProperty('Starlight.Theme.FocusGlow'), 'F5C27A')
        self.assertFalse(self.writes)
        self.kodi.conditions.add('System.HasAddon(visualization.starlight)')
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Neon'
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Stop1'), '0A0A12')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Stop2'), '7C3AED')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Stop3'), 'EC4899')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Stop4'), '22D3EE')
        palette_file = self.profile / 'addon_data/visualization.starlight/palette.txt'
        self.assertEqual(palette_file.read_text(encoding='utf-8'), '0A0A12 7C3AED EC4899 22D3EE 0\n')
        count_after_first = len(self.writes)
        self.assertGreaterEqual(count_after_first, 6)
        service.refresh()
        self.assertEqual(len(self.writes), count_after_first)
        self.home.props.clear()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Name'), 'Neon')

    def test_picker_apply_preserves_cursor_and_waits_for_loaded_window(self):
        self.kodi.conditions.add('Window.IsActive(11108)')
        self.home.setProperty('Starlight.Theme.Picker.Group', 'single')
        self.kodi.labels['Container(619).Position'] = '5'
        self.theme.apply('Solar Flare')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Picker.Offset'), '0')
        service = self.theme.ThemeService()
        service.refresh()
        self.assertNotIn('ActivateWindow(11108)', self.kodi.builtins)
        self.home.setProperty('Starlight.Theme.Refresh', 'true')
        service.refresh()
        self.assertIn('ActivateWindow(11108)', self.kodi.builtins)
        self.theme.restore()
        self.assertEqual(self.kodi.builtins[-3:], ['SetFocus(619,0,absolute)',
                                                   'SetFocus(619,7,absolute)', 'SetFocus(619,7,absolute)'])
        self.assertEqual(self.home.getProperty('Starlight.Theme.Picker.Pending'), '')

    def test_manual_custom_theme_edit_and_visualiser_mode(self):
        dispatch = importlib.import_module('default').dispatch
        with patch.object(self.theme.xbmcgui, 'Dialog', return_value=SimpleNamespace(
            select=lambda title, options: 0,
            input=lambda title, defaultt='': '#12AB34',
        )):
            dispatch(['theme.edit', 'slot=3'])
        self.assertEqual(self.theme.load_custom_stops()[2], '12AB34')
        dispatch(['theme', 'Custom'])
        self.assertEqual(self.kodi.labels['Skin.CurrentColourTheme'], 'Custom')
        service = self.theme.ThemeService()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Name'), 'Manual')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Stop3'), '12AB34')
        with patch.object(self.theme.xbmcgui, 'Dialog', return_value=SimpleNamespace(
            select=lambda title, options: 1,
        )):
            dispatch(['theme.visualiser'])
        palette_file = self.profile / 'addon_data/visualization.starlight/palette.txt'
        self.assertTrue(palette_file.read_text(encoding='utf-8').endswith(' 1\n'))
        with self.assertRaises(ValueError):
            dispatch(['theme.edit', 'slot=5'])

    def test_external_apply_does_not_reopen_picker_and_missing_catalog_falls_back(self):
        self.theme.apply('Orion')
        self.home.setProperty('Starlight.Theme.Refresh', 'true')
        self.theme.ThemeService().refresh()
        self.assertNotIn('ActivateWindow(11108)', self.kodi.builtins)
        with patch.object(self.theme.xbmcvfs, 'File', side_effect=OSError):
            service = self.theme.ThemeService()
            service.refresh()
            self.assertEqual(self.home.getProperty('Starlight.Theme.Name'), 'Event Horizon')
            with self.assertRaises(ValueError):
                self.theme.apply('Orion')


if __name__ == '__main__':
    unittest.main()
