"""Theme failures: invalid name, RPC rejection, missing catalog or visualiser,
stale properties after reload, duplicate writes, wrong picker group or scroll,
manual slot validation, palette.txt sync, and visualiser colour mode selection.
Performance contract: Manual colours written as skin strings (guisettings.xml rewrites);
Manual properties missing before the first refresh; file, XML or property work on a
steady tick; an external custom-theme.json change never noticed; a failed palette read
cached; the picker reopened after slow visualiser writes; restore() projecting Manual
colours for another theme; a forced refresh that skips the reload.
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


class ThemeCase(unittest.TestCase):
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


class ThemeTests(ThemeCase):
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


class ThemePerformanceTests(ThemeCase):
    def custom(self):
        return {key[len('Starlight.Theme.Custom.'):]: value for key, value in self.home.props.items()
                if key.startswith('Starlight.Theme.Custom.')}

    def count_reads(self):
        reads = []
        original = self.theme.xbmcvfs.File

        def counted(name):
            reads.append(name)
            return original(name)
        self.theme.xbmcvfs.File = counted
        real = Path.read_text

        def read_text(path, *args, **kwargs):
            reads.append(str(path))
            return real(path, *args, **kwargs)
        patcher = patch.object(Path, 'read_text', read_text)
        patcher.start()
        self.addCleanup(patcher.stop)
        return reads

    def count_writes(self):
        writes = []
        original = self.home.setProperty

        def counted(name, value):
            writes.append(name)
            original(name, value)
        self.home.setProperty = counted
        return writes

    def test_manual_colours_are_home_properties_and_never_skin_strings(self):
        stops = ['0A0A12', '7C3AED', 'EC4899', '22D3EE']
        self.theme.project_custom_strings(stops)
        argb, _ = self.theme.derive_custom_colors(stops)
        expected = dict(argb, hex_1='0A0A12', hex_2='7C3AED', hex_3='EC4899', hex_4='22D3EE')
        self.assertEqual(self.custom(), expected)
        self.assertFalse([call for call in self.kodi.builtins if 'Skin.SetString' in call])
        writes = self.count_writes()
        self.theme.project_custom_strings(stops)
        self.assertEqual(writes, [])
        stops[2] = '12AB34'
        self.theme.project_custom_strings(stops)
        self.assertIn('Starlight.Theme.Custom.hex_3', writes)
        self.assertNotIn('Starlight.Theme.Custom.hex_1', writes)

    def test_service_start_projects_saved_manual_colours_before_the_first_refresh(self):
        self.theme.save_custom_stops(['0A0A12', '7C3AED', 'EC4899', '22D3EE'])
        self.theme.ThemeService()
        self.assertEqual(self.custom()['hex_4'], '22D3EE')
        self.assertEqual(self.custom()['accent'], self.theme.derive_custom_colors(
            ['0A0A12', '7C3AED', 'EC4899', '22D3EE'])[0]['accent'])
        self.kodi.skin = 'skin.other'
        self.home.props.clear()
        self.theme.ThemeService()
        self.assertEqual(self.custom(), {})

    def test_service_writes_theme_colours_to_the_screensaver_once(self):
        """Failure cases: the screensaver keeps the old colour after a theme change, an absent
        screensaver gets settings, or every tick rewrites the settings."""
        service = self.theme.ThemeService()
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Orion'
        service.refresh()
        self.assertFalse([write for write in self.writes if write[0] == 'screensaver.starlight'])
        self.kodi.conditions.add('System.HasAddon(screensaver.starlight)')
        service.refresh()
        self.assertEqual(self.saved_settings[('screensaver.starlight', 'theme_accent')], 'F3ADD1')
        self.assertEqual(self.saved_settings[('screensaver.starlight', 'theme_accent2')], '9ADCE8')
        count = len(self.writes)
        for _ in range(5):
            service.refresh()
        self.assertEqual(len(self.writes), count)
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Neon'
        service.refresh()
        self.assertEqual(self.saved_settings[('screensaver.starlight', 'theme_accent')], 'EC4899')

    def test_steady_ticks_read_no_files_and_write_no_properties(self):
        self.kodi.conditions.add('System.HasAddon(visualization.starlight)')
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Neon'
        service = self.theme.ThemeService()
        service.refresh()
        reads, writes, settings = self.count_reads(), self.count_writes(), len(self.writes)
        for _ in range(20):
            service.refresh()
        self.assertEqual((reads, writes, len(self.writes)), ([], [], settings))
        self.kodi.labels['Skin.String(Visualiser.ColorMode)'] = 'mono'
        service.refresh()
        palette_file = self.profile / 'addon_data/visualization.starlight/palette.txt'
        self.assertTrue(palette_file.read_text(encoding='utf-8').endswith(' 1\n'))
        self.assertEqual(self.saved_settings[('visualization.starlight', 'color_mode')], '1')

    def test_refresh_property_and_forced_refresh_reload_the_catalog_and_palette(self):
        service = self.theme.ThemeService()
        service.refresh()
        reads = self.count_reads()
        self.home.setProperty('Starlight.Theme.Refresh', 'true')
        service.refresh()
        self.assertTrue(any(name.endswith('themes.json') for name in reads))
        self.assertEqual(self.home.getProperty('Starlight.Theme.Refresh'), '')
        reads.clear()
        service.refresh(force=True)
        self.assertTrue(any(name.endswith('themes.json') for name in reads))
        self.assertTrue(any(name.endswith('defaults.xml') for name in reads))

    def test_external_custom_file_change_is_seen_on_the_fallback_check(self):
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Custom'
        service = self.theme.ThemeService()
        service.refresh()
        self.theme.save_custom_stops(['0A0A12', '7C3AED', '12AB34', '22D3EE'])
        service.refresh()
        # The fallback check has not come due yet.
        self.assertNotEqual(self.home.getProperty('Starlight.Theme.Stop3'), '12AB34')
        service.checked -= service.FALLBACK
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Stop3'), '12AB34')
        self.assertEqual(self.custom()['hex_3'], '12AB34')

    def test_lost_manual_properties_are_projected_again(self):
        service = self.theme.ThemeService()
        service.refresh()
        self.home.props.clear()
        service.checked -= service.FALLBACK
        service.refresh()
        self.assertEqual(self.custom()['hex_1'], '080C14')
        self.assertEqual(self.home.getProperty('Starlight.Theme.Name'), 'Event Horizon')

    def test_failed_palette_read_is_not_cached(self):
        theme = next(row for row in self.theme.catalog() if row['name'] == 'Neon')
        with patch.object(self.theme.xbmcvfs, 'File', side_effect=OSError):
            fallback = self.theme.palette_info(theme)
        self.assertEqual(fallback[1], 'F5C27A')
        self.assertEqual(self.theme.palette_info(theme)[1], 'EC4899')
        reads = self.count_reads()
        self.assertEqual(self.theme.palette_info(theme)[1], 'EC4899')
        self.assertEqual(reads, [])

    def test_a_failed_palette_read_is_retried_on_the_next_tick(self):
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Neon'
        service = self.theme.ThemeService()
        with patch.object(self.theme.xbmcvfs, 'File', side_effect=OSError):
            service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Accent'), 'F5C27A')
        service.refresh()
        self.assertEqual(self.home.getProperty('Starlight.Theme.Accent'), 'EC4899')

    def skin_strings(self):
        return [call for call in self.kodi.builtins if call.startswith('Skin.SetString(Theme.Custom.')]

    def store_skin_strings(self):
        # Kodi stores each Skin.SetString, so the next read returns the written value.
        written = dict(call[len('Skin.SetString(Theme.Custom.'):-1].split(',', 1) for call in self.skin_strings())
        for key, value in written.items():
            self.kodi.labels['Skin.String(Theme.Custom.%s)' % key] = value
        self.kodi.builtins.clear()
        return written

    def test_manual_commits_write_the_boot_fallback_strings_once(self):
        stops = ['0A0A12', '7C3AED', 'EC4899', '22D3EE']
        argb, _ = self.theme.derive_custom_colors(stops)
        self.theme.persist_custom_strings(stops)
        written = self.store_skin_strings()
        self.assertEqual(written, dict(argb, hex_1='0A0A12', hex_2='7C3AED', hex_3='EC4899', hex_4='22D3EE'))
        self.theme.persist_custom_strings(stops)
        self.assertEqual(self.skin_strings(), [])
        dispatch = importlib.import_module('default').dispatch
        with patch.object(self.theme.xbmcgui, 'Dialog', return_value=SimpleNamespace(
            select=lambda title, options: 0,
            input=lambda title, defaultt='': '12AB34',
        )):
            dispatch(['theme.edit', 'slot=1'])
        self.assertIn('Skin.SetString(Theme.Custom.hex_1,12AB34)', self.skin_strings())
        # Preview ticks and service refreshes never write a skin string.
        self.store_skin_strings()
        service = self.theme.ThemeService()
        for _ in range(5):
            service.refresh()
        self.assertEqual(self.skin_strings(), [])

    def test_service_start_repairs_stale_boot_fallback_strings_for_starlight_only(self):
        self.theme.save_custom_stops(['0A0A12', '7C3AED', 'EC4899', '22D3EE'])
        self.kodi.skin = 'skin.other'
        self.theme.ThemeService()
        self.assertEqual(self.skin_strings(), [])
        self.kodi.skin = 'skin.starlight'
        self.theme.ThemeService()
        self.assertIn('Skin.SetString(Theme.Custom.hex_4,22D3EE)', self.skin_strings())

    def test_picker_reopens_before_visualiser_settings_are_written(self):
        self.kodi.conditions.update({'Window.IsActive(11108)', 'System.HasAddon(visualization.starlight)'})
        self.home.setProperty('Starlight.Theme.Picker.Group', 'single')
        self.kodi.labels['Container(619).Position'] = '0'
        service = self.theme.ThemeService()
        service.refresh()
        self.theme.apply('Quasar')
        order = []
        builtins = patch.object(self.theme.xbmc, 'executebuiltin', order.append)
        builtins.start()
        self.addCleanup(builtins.stop)
        before = len(self.writes)
        original = self.saved_settings.__setitem__

        class Settings(dict):
            def __setitem__(inner, key, value):
                order.append('setting')
                original(key, value)
        self.saved_settings = Settings(self.saved_settings)
        self.home.setProperty('Starlight.Theme.Refresh', 'true')
        service.refresh()
        self.assertGreater(len(self.writes), before)
        self.assertEqual(order[0], 'ActivateWindow(11108)')
        self.assertIn('setting', order)

    def test_restore_projects_manual_colours_only_for_the_manual_theme(self):
        self.theme.restore()
        self.assertEqual(self.custom(), {})
        self.kodi.labels['Skin.CurrentColourTheme'] = 'Custom'
        self.home.setProperty('Starlight.Theme.Picker.Group', 'manual')
        self.theme.restore()
        self.assertEqual(self.custom()['hex_1'], '080C14')
        self.assertIn('SetFocus(630)', self.kodi.builtins)


if __name__ == '__main__':
    unittest.main()
