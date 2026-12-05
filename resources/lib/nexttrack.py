"""Read the active music queue and publish the Starlight countdown."""
import math
import time

import xbmc

from .kodi import RpcError, home, join_names, publish, rpc

PREFIX = 'Starlight.NextTrack.'
KEYS = ('Title', 'Artist', 'Album', 'Art', 'Remaining', 'Active', 'Available', 'Progress')
FIELDS = ['title', 'artist', 'album', 'art', 'file']
# Seconds between checks while no audio plays or the user paused audio. Player and Playlist
# notifications wake the service at once.
IDLE = 30
# Player events that end a user pause. Kodi also reports speed 0 while audio buffers, without
# Player.OnPause, so only the pause event allows the IDLE wait.
RESUME_EVENTS = ('Player.OnResume', 'Player.OnPlay', 'Player.OnAVStart', 'Player.OnStop')
# Seconds a fetched next queue item stays valid without a Playlist notification.
QUEUE_TTL = 5


def seconds(value):
    return sum(float(value.get(key, 0)) * scale for key, scale in (
        ('hours', 3600), ('minutes', 60), ('seconds', 1), ('milliseconds', .001)))


class NextTrackService:
    def __init__(self):
        self.window = home()
        # Last value written per key. The first clear() in a process always writes.
        self.published = {}
        self.cleared = False
        self.queue = None
        self.generation = 0
        # True between Player.OnPause and the next resume, play or stop event.
        self.paused = False

    def invalidate(self):
        """Drop the cached next queue item after a Playlist or Player notification."""
        self.generation += 1

    def put(self, key, value):
        if self.published.get(key) != value:
            publish(self.window, PREFIX + key, value)
            self.published[key] = value
        if value:
            self.cleared = False

    def clear(self):
        if self.cleared:
            return
        for key in KEYS:
            publish(self.window, PREFIX + key, '')
        self.published = dict.fromkeys(KEYS, '')
        self.cleared = True

    def offset_item(self):
        if xbmc.getCondVisibility('Playlist.IsRepeatOne'):
            return {}, 0
        track = {key: xbmc.getInfoLabel('MusicPlayer.offset(1).' + label)
                 for key, label in (('title', 'Title'), ('artist', 'Artist'),
                                    ('album', 'Album'), ('thumb', 'Cover'))}
        remaining = xbmc.getInfoLabel('Player.TimeRemaining(ss)')
        return track, float(remaining or 0)

    def next_item(self, state):
        """The raw next queue entry, cached until the queue position, repeat mode or playlist changes."""
        key = (state['playlistid'], state['position'], state['repeat'], self.generation)
        now = time.monotonic()
        if self.queue and self.queue[0] == key and now - self.queue[1] < QUEUE_TTL:
            return dict(self.queue[2])
        position = state['position']
        result = rpc('Playlist.GetItems', playlistid=state['playlistid'],
                     limits={'start': position, 'end': position + 2}, properties=FIELDS)
        items = result.get('items', [])
        if len(items) > 1:
            track = dict(items[1])
        elif state['repeat'] == 'all' and result.get('limits', {}).get('total', 0) > 1:
            wrapped = rpc('Playlist.GetItems', playlistid=state['playlistid'],
                          limits={'start': 0, 'end': 1}, properties=FIELDS)
            track = dict((wrapped.get('items') or [{}])[0])
        else:
            track = {}
        self.queue = (key, now, track)
        return dict(track)

    def queue_item(self, state):
        if state['repeat'] == 'one':
            return {}
        if state['position'] < 0 or state['playlistid'] < 0:
            return self.offset_item()[0]
        track = self.next_item(state)
        if not track:
            return {}
        # Match the exact queued URL before accepting delayed Spotify hooks.
        hook_file = self.window.getProperty('Spotify.NextTrackFile')
        if (hook_file and hook_file == track.get('file')
                and self.window.getProperty('Spotify.CurrentTrackId')):
            for key, label in (('title', 'Title'), ('artist', 'Artist'), ('album', 'Album')):
                track[key] = track.get(key) or self.window.getProperty('Spotify.NextTrack' + label)
            art = dict(track.get('art') or {})
            art['thumb'] = art.get('thumb') or self.window.getProperty('Spotify.NextTrackThumb')
            track['art'] = art
        return track

    def refresh(self):
        try:
            if xbmc.getSkinDir() != 'skin.starlight':
                self.clear()
                return 5
            players = rpc('Player.GetActivePlayers')
            audio = next((player for player in players if player['type'] == 'audio'), None)
            if audio is None:
                self.clear()
                return IDLE
            if self.published.get('Available') and self.window.getProperty(PREFIX + 'Available') != 'true':
                # Another writer cleared the properties. Write every value again.
                self.published = {}
            paused = False
            try:
                state = rpc('Player.GetProperties', playerid=audio['playerid'], properties=[
                    'time', 'totaltime', 'speed', 'position', 'playlistid', 'repeat'])
                remaining = seconds(state['totaltime']) - seconds(state['time'])
                paused = state.get('speed') == 0
                if not seconds(state['totaltime']):
                    remaining = 0
                track = self.queue_item(state)
            except RpcError:
                track, remaining = self.offset_item()
            if not math.isfinite(remaining):
                remaining = 0
            title = track.get('title') or track.get('label') or ''
            art = track.get('art') or {}
            cover = next((art[key] for key in ('thumb', 'poster', 'icon', 'fanart') if art.get(key)), '')
            cover = cover or track.get('thumb', '')
            if not cover and title:
                # JSON-RPC fills art only for library items. The player label also finds folder art.
                cover = xbmc.getInfoLabel('MusicPlayer.offset(1).Cover')
            if cover == 'DefaultAlbumCover.png':
                cover = ''
            active = bool(title) and 0 < remaining <= 15
            values = {
                'Title': title, 'Artist': join_names(track.get('artist')),
                'Album': track.get('album', ''), 'Art': cover,
                'Available': 'true' if title else '',
                'Remaining': str(math.ceil(remaining)) if active else '',
                'Progress': str(round(remaining / 15 * 100)) if active else '',
                'Active': 'true' if active else '',
            }
            # Hide the pill before replacing metadata. Publish Active last.
            if any(self.published.get(key) != str(values[key]) for key in ('Title', 'Artist', 'Album', 'Art')):
                self.put('Active', '')
            for key, value in values.items():
                self.put(key, str(value))
            if paused and self.paused:
                return IDLE
            if active:
                # Wake when the displayed whole second changes.
                return max(.05, remaining - math.ceil(remaining) + 1)
            return max(.1, min(5, remaining - 15)) if remaining > 15 else 5
        except (RpcError, KeyError, TypeError, ValueError, AttributeError):
            self.clear()
            return 5


class QueueMonitor(xbmc.Monitor):
    """Wake the queue service on Player and Playlist notifications.

    Kodi constructs xbmc.Monitor with no arguments, so the owner assigns service afterwards.
    """
    dirty = True
    service = None

    def onNotification(self, sender, method, data):
        if method.startswith(('Player.', 'Playlist.')):
            if self.service is not None:
                self.service.invalidate()
                if method == 'Player.OnPause':
                    self.service.paused = True
                elif method in RESUME_EVENTS:
                    self.service.paused = False
            self.dirty = True
