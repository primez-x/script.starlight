"""Kodi service entry point: theme state, next-track countdown, and warm NotifyAll commands."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import threading
import time
import traceback

import xbmc
import xbmcgui
import xbmcvfs

from resources.lib.nexttrack import NextTrackService, QueueMonitor
from resources.lib.themes import ThemeService

SENDER = 'script.starlight'
# Non-modal commands that NotifyAll(script.starlight,<command>[,<json object>]) may run here.
# RunScript(script.starlight,...) still routes every command through default.py.
COMMANDS = ('theme.refresh', 'theme.restore', 'config.repair', 'config.focus', 'music.like', 'search')
TICK = .25
# Kodi events that change what the skin's Home board shows. Home keeps a 15-second board
# snapshot per Starlight.Board.Token, so each event drops the token and the next Home load reads fresh data.
BOARD_EVENTS = ('VideoLibrary.OnUpdate', 'VideoLibrary.OnRemove', 'VideoLibrary.OnScanFinished',
                'AudioLibrary.OnUpdate', 'AudioLibrary.OnRemove', 'AudioLibrary.OnScanFinished',
                'Player.OnStop')
BOARD_TOKEN = 'Starlight.Board.Token'
# Home window property that is set only while ServiceMonitor listens. The skin sends NotifyAll while
# the property is set and RunScript otherwise, so a command sent at boot, during an update restart,
# or after a crash still runs.
LIVENESS = 'Starlight.Service'
SKIN = 'skin.starlight'
# Seconds before the next try after a failed next-track refresh.
RETRY = 1.0
KEYMAP_NAME = 'starlight-visualisation.xml'
KEYMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<keymap>\n'
    '  <Visualisation>\n'
    '    <remote>\n'
    '      <up>Up</up>\n'
    '      <down>Down</down>\n'
    '    </remote>\n'
    '    <keyboard>\n'
    '      <up>Up</up>\n'
    '      <down>Down</down>\n'
    '    </keyboard>\n'
    '    <joystick profile="game.controller.default">\n'
    '      <up>Up</up>\n'
    '      <down>Down</down>\n'
    '    </joystick>\n'
    '  </Visualisation>\n'
    '</keymap>\n'
)


class KeymapSync:
    """Keep Starlight's Visualisation Up/Down keymap active only while Starlight runs."""

    def __init__(self):
        self.active = None

    def sync(self):
        want = xbmc.getSkinDir() == SKIN
        if want == self.active:
            return
        profile = xbmcvfs.translatePath('special://profile/')
        if not profile or not Path(profile).is_dir():
            self.active = want
            return
        folder = Path(profile) / 'keymaps'
        target = folder / KEYMAP_NAME
        changed = False
        if want:
            folder.mkdir(parents=True, exist_ok=True)
            existing = target.read_text(encoding='utf-8') if target.is_file() else None
            if existing != KEYMAP_XML:
                tmp = folder / (KEYMAP_NAME + '.tmp')
                tmp.write_text(KEYMAP_XML, encoding='utf-8')
                os.replace(tmp, target)
                changed = True
        elif target.is_file():
            target.unlink()
            changed = True
        self.active = want
        if changed:
            xbmc.executebuiltin('Action(ReloadKeymaps)')


def arguments(data):
    """Turn NotifyAll JSON data into the key=value arguments that default.dispatch validates."""
    value = json.loads(data) if data else None
    if value is None:
        return []
    if not isinstance(value, dict) or not all(
            isinstance(key, str) and isinstance(item, str) for key, item in value.items()):
        raise ValueError('NotifyAll data must be a JSON object of strings.')
    return [key + '=' + item for key, item in value.items()]


def execute(argv):
    import default
    try:
        default.main(argv)
    except Exception:  # pylint: disable=broad-except
        # default.main reports user errors. Keep an unexpected worker error out of the service loop.
        xbmc.log('[script.starlight] The %s command failed.' % argv[0], xbmc.LOGWARNING)


class ServiceMonitor(QueueMonitor):
    """Queue wake-ups plus Other.<command> notifications from script.starlight."""

    def __init__(self):
        super().__init__()
        self.theme = False
        # Config and theme commands share module state (config._reload), so they run one at a time.
        self.serial = ThreadPoolExecutor(max_workers=1)

    def onNotification(self, sender, method, data):
        super().onNotification(sender, method, data)
        if method in BOARD_EVENTS:
            xbmcgui.Window(10000).clearProperty(BOARD_TOKEN)
        if sender != SENDER or not method.startswith('Other.'):
            return
        command = method[len('Other.'):]
        if command not in COMMANDS:
            return
        if command == 'theme.refresh':
            self.theme = True
            return
        try:
            argv = [command] + arguments(data)
        except ValueError:
            xbmc.log('[script.starlight] Ignored a %s notification with bad data.' % command, xbmc.LOGWARNING)
            return
        if command == 'search':
            # A newer request token cancels an older Search worker, so workers never queue.
            threading.Thread(target=execute, args=(argv,), daemon=True).start()
        else:
            self.serial.submit(execute, argv)

    def take_theme(self):
        force, self.theme = self.theme, False
        return force

    def take_queue(self):
        dirty, self.dirty = self.dirty, False
        return dirty

    def close(self):
        self.serial.shutdown(wait=False, cancel_futures=True)


def guarded(name, step, failures):
    """Run one service step. An error returns None, so one bad tick cannot stop the service.

    A repeated identical error is logged once, so a stuck fault cannot flood the log.
    """
    try:
        result = step()
    except Exception as error:  # pylint: disable=broad-except
        message = '%s: %s' % (type(error).__name__, error)
        if failures.get(name) != message:
            failures[name] = message
            xbmc.log('[script.starlight] The %s refresh failed.\n%s' % (name, traceback.format_exc()),
                     xbmc.LOGERROR)
        return None
    failures.pop(name, None)
    return result


def run():
    service = NextTrackService()
    monitor = ServiceMonitor()
    monitor.service = service
    themes = ThemeService()
    keymap = KeymapSync()
    service.clear()
    due = 0
    failures = {}
    home = xbmcgui.Window(10000)
    token = str(time.monotonic_ns())
    home.setProperty(LIVENESS, token)
    if xbmc.getSkinDir() == SKIN:
        # A Home load before this service listened sent its repair to RunScript or lost it.
        monitor.serial.submit(execute, ['config.repair'])
    try:
        while not monitor.abortRequested():
            guarded('keymap', keymap.sync, failures)
            guarded('theme', lambda: themes.refresh(force=monitor.take_theme()), failures)
            now = time.monotonic()
            if monitor.take_queue() or now >= due:
                wait = guarded('next-track', service.refresh, failures)
                due = now + (RETRY if wait is None else wait)
            # Tick for the theme Refresh property, and wake on the exact countdown second.
            if monitor.waitForAbort(max(.01, min(TICK, due - time.monotonic()))):
                break
    finally:
        # A newer service instance may own the property already. Leave its token in place.
        if home.getProperty(LIVENESS) == token:
            home.clearProperty(LIVENESS)
        monitor.close()
        service.clear()


if __name__ == '__main__':
    run()
