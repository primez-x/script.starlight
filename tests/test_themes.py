"""Theme failures: invalid name, RPC rejection, missing catalog or visualiser,
stale properties after reload, duplicate writes, wrong picker group or scroll,
restore after external apply, and an apply that needs a second reload.
"""
import importlib
import io
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from fakes import Kodi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ThemeTests(unittest.TestCase):
    def setUp(self):
        self.kodi = Kodi().install()
        self.writes = []
        addon = ModuleType('xbmcaddon')
        addon.Addon = lambda name: SimpleNamespace(setSetting=lambda key, value: self.writes.append((name, key, value)),
                                                   getSetting=lambda key: '')
        vfs = ModuleType('xbmcvfs')
        rows = [{'id': key, 'name': name, 'group': group, 'setting': setting}
                for key, name, group, setting in (
                    ('event-horizon', 'Event Horizon', 'single', 'SKINDEFAULT'),
                    ('quasar', 'Quasar', 'single', 'Quasar'),
                    ('red-giant', 'Red Giant', 'single', 'Red Giant'),
                    ('pulsar', 'Pulsar', 'single', 'Pulsar'),
                    ('blue-supergiant', 'Blue Supergiant', 'single', 'Blue Supergiant'),
                    ('white-dwarf', 'White Dwarf', 'single', 'White Dwarf'),
                    ('brown-dwarf', 'Brown Dwarf', 'single', 'Brown Dwarf'),
                    ('solar-flare', 'Solar Flare', 'single', 'Solar Flare'),
                    ('orion', 'Orion', 'multi', 'Orion'))]
        palette = '<colors><color name="accent">FFF3ADD1</color><color name="accent_2">FF9ADCE8</color></colors>'
        default = '<colors><color name="accent">FFF5C27A</color><color name="accent_2">FFF5C27A</color></colors>'
        def file(name):
            if name.endswith('themes.json'):
                return io.StringIO(json.dumps({'themes': rows}))
            return io.StringIO(palette if name.endswith('Orion.xml') else default)
        vfs.File = file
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

    def test_service_publishes_properties_and_guards_optional_visualiser(self):
        service = self.theme.ThemeService()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Name'), 'Event Horizon')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Accent'), 'F5C27A')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Accent2'), 'F5C27A')
        self.assertFalse(self.writes)
        self.kodi.conditions.add('System.HasAddon(visualization.starlight)')
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Orion'
        service.refresh()
        self.assertEqual([row[2] for row in self.writes], ['F3ADD1', '9ADCE8'])
        service.refresh()
        self.assertEqual(len(self.writes), 2)
        self.home.props.clear()
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Name'), 'Orion')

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
