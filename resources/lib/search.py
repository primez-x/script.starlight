"""Merge native library matches with separate optional provider rows."""
import json
import re
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import xbmc
import xbmcgui

from .actions import ARTIST_ROUTES, music_window, spotify_id, spotify_search
from .kodi import RpcError, home, join_names, positive_id, publish, rpc, rpc_batch, words

ROWS = ('top', 'movies', 'tvshows', 'episodes', 'music', 'spotify', 'people',
        'collections', 'genres', 'plex')
VIDEO = {'movie': 'movies', 'tvshow': 'tvshows', 'episode': 'episodes'}
SHAPES = {'movie': 'poster', 'tvshow': 'poster', 'episode': 'landscape',
          'song': 'square', 'album': 'square', 'artist': 'circle', 'person': 'circle',
          'set': 'poster', 'genre': 'square'}
PREFIX = 'Starlight.Search.'
PKC = 'plugin://plugin.video.plexkodiconnect/starlight/'
PAGE = 200
# Movies and shows carry full cast lists, so the staged first response reads at most this many
# cast pages per library. The final response reads the rest.
ACTOR_PAGES = 2
# Library.HasContent() names. Kodi caches each answer until the next library scan or clean.
CONTENT = {'movie': 'movies', 'tvshow': 'tvshows', 'episode': 'tvshows', 'song': 'music',
           'album': 'music', 'artist': 'music', 'set': 'movies'}
SOURCES = (
    ('VideoLibrary.GetMovies', 'movies', 'movie', ['title', 'art', 'year', 'playcount', 'resume']),
    ('VideoLibrary.GetTVShows', 'tvshows', 'tvshow', ['title', 'art', 'year', 'playcount', 'episode', 'watchedepisodes']),
    ('VideoLibrary.GetEpisodes', 'episodes', 'episode', ['title', 'art', 'playcount', 'resume', 'season', 'episode', 'showtitle']),
    ('AudioLibrary.GetSongs', 'songs', 'song', ['title', 'art', 'artist', 'album', 'playcount']),
    ('AudioLibrary.GetAlbums', 'albums', 'album', ['title', 'art', 'artist', 'playcount']),
    ('AudioLibrary.GetArtists', 'artists', 'artist', ['art', 'thumbnail']),
    ('VideoLibrary.GetMovieSets', 'sets', 'set', ['title', 'art', 'playcount']),
)
GENRES = (('movie', 'movies'), ('tvshow', 'tvshows'), ('music', 'music'))


def found(needles, haystack):
    """True when the query words start consecutive title words."""
    return bool(needles) and any(
        all(haystack[start + offset].startswith(word) for offset, word in enumerate(needles))
        for start in range(len(haystack) - len(needles) + 1))


def matches(query, title):
    return found(words(query), words(title))


def row_name(record):
    if record['source'] == 'plex':
        return 'plex'
    if record['source'] == 'spotify':
        return 'spotify'
    return {**VIDEO, 'song': 'music', 'album': 'music', 'artist': 'music',
            'person': 'people', 'set': 'collections', 'genre': 'genres'}[record['type']]


def rank_key(record, title_words=None):
    kind = record['type']
    tier = 1 if kind in ('person', 'artist') else 2 if kind in ('set', 'genre') else 0
    resume = (record.get('resume') or {}).get('position', 0)
    progress = record.get('inprogress') or resume > 0
    status = 0 if progress else 2 if record.get('playcount', 0) > 0 else 1
    source_rank = 0 if record['source'] == 'library' else 1
    if title_words is None:
        title_words = words(record['title'])
    return tier, status, source_rank, title_words, record['source'], kind, str(record['id'])


def canonical(record):
    return json.dumps(record, sort_keys=True)


def rank(query, records):
    rows = {name: [] for name in ROWS}
    needles = words(query)
    unique = {}
    # Filter first. Among duplicates keep the smallest canonical record, so provider order never matters.
    for record in records:
        if record.get('type') not in SHAPES or record.get('source') not in ('library', 'spotify', 'plex'):
            continue
        title_words = words(record.get('title'))
        if not found(needles, title_words):
            continue
        key = (record['source'], record['type'], str(record['id']))
        held = unique.get(key)
        if held is None or canonical(record) < canonical(held[0]):
            unique[key] = record, title_words
    for record, title_words in sorted(unique.values(), key=lambda pair: rank_key(*pair)):
        name = row_name(record)
        rows[name].append(record)
        if name != 'plex':
            rows['top'].append(record)
    return rows


def pages(method, key, params, current, first=None, limit=None, start=0):
    """Yield items page by page from start. first is a prefetched first page; limit caps the page count."""
    count = 0
    while current():
        if first is not None:
            result, first = first, None
        else:
            result = rpc(method, **params, limits={'start': start, 'end': start + PAGE})
        items = result.get(key, [])
        if not isinstance(items, list):
            raise RpcError(method)
        yield from items
        count += 1
        limits = result.get('limits', {})
        end = limits.get('end', start + len(items))
        if not items or end <= start or end >= limits.get('total', end) or limit and count >= limit:
            break
        start = end


def has_content(library):
    return xbmc.getCondVisibility('Library.HasContent(%s)' % library)


def text_filter(field, term):
    return {'field': field, 'operator': 'contains', 'value': term}


def library_record(item, kind):
    ident = positive_id(item[kind + 'id'])
    art = dict(item.get('art') or {})
    if item.get('thumbnail'):
        art.setdefault('thumb', item['thumbnail'])
    record = {'id': str(ident), 'type': kind, 'source': 'library',
              'title': item.get('title') or item.get('label') or '', 'art': art}
    for key in ('artist', 'album', 'year', 'playcount', 'resume', 'season', 'episode', 'showtitle'):
        if key in item:
            record[key] = item[key]
    if kind == 'tvshow':
        watched, total = item.get('watchedepisodes', 0), item.get('episode', 0)
        record['inprogress'] = 0 < watched < total
    return record


def collect(query, spotify=False, plex=False, current=lambda: True):
    records, errors = [], set()
    needles = words(query)
    if not needles:
        return records, errors
    # Contains selects candidates. The ranker enforces word-start matches. Only the first word
    # filters: Kodi compares raw text, so "miserables" in the filter would miss "Misérables".
    term = query.strip().split()[0]
    plans = []
    for method, key, kind, fields in SOURCES:
        if not has_content(CONTENT[kind]):
            continue
        params = {'properties': fields}
        if kind != 'set':
            params['filter'] = text_filter('artist' if kind == 'artist' else 'album' if kind == 'album' else 'title', term)
        plans.append((method, key, kind, params))
    for media, library in GENRES:
        if has_content(library):
            method = 'AudioLibrary.GetGenres' if media == 'music' else 'VideoLibrary.GetGenres'
            plans.append((method, 'genres', 'genre:' + media, {} if media == 'music' else {'type': media}))
    if not current():
        return records, errors
    # One JSON-RPC batch reads the first page of every library source.
    firsts = rpc_batch([(method, dict(params, limits={'start': 0, 'end': PAGE}))
                        for method, key, kind, params in plans]) if plans else []
    genres = []
    for (method, key, kind, params), first in zip(plans, firsts):
        if kind.startswith('genre:'):
            genres.append((method, kind[len('genre:'):], params, first))
            continue
        if not current():
            return records, errors
        try:
            if isinstance(first, RpcError):
                raise first
            for item in pages(method, key, params, current, first):
                records.append(library_record(item, kind))
        except (RpcError, KeyError, TypeError, ValueError):
            errors.add(row_name({'type': kind, 'source': 'library'}))
    actors, failed = people(query, current)
    records += actors
    errors |= failed
    for method, media, params, first in genres:
        try:
            if isinstance(first, RpcError):
                raise first
            for item in pages(method, 'genres', params, current, first):
                record = library_record(item, 'genre')
                record['id'] = media + ':' + record['id']
                record['media'] = media
                records.append(record)
        except (RpcError, KeyError, TypeError, ValueError):
            errors.add('genres')
    more, failed = collect_providers(query, spotify, plex, current)
    return records + more, errors | failed


def people(query, current, rest=False):
    """Library actors whose names start with the query words.

    Kodi exposes actor filters on movies and shows, rather than an actor RPC. The staged first
    response reads at most ACTOR_PAGES cast pages per library and needs two letters, because a
    one-letter query reads the cast of nearly every title. rest=True reads what the first pass
    skipped, so the final response holds every match.
    """
    records, errors = [], set()
    needles = words(query)
    if not needles:
        return records, errors
    short = len(needles) == 1 and len(needles[0]) == 1
    if short and not rest:
        return records, errors
    start = ACTOR_PAGES * PAGE if rest and not short else 0
    term = query.strip().split()[0]
    for method, key, library in (('VideoLibrary.GetMovies', 'movies', 'movies'),
                                 ('VideoLibrary.GetTVShows', 'tvshows', 'tvshows')):
        if not current() or not has_content(library):
            continue
        try:
            params = {'filter': text_filter('actor', term), 'properties': ['cast']}
            for item in pages(method, key, params, current, limit=None if rest else ACTOR_PAGES, start=start):
                for actor in item.get('cast', []):
                    if found(needles, words(actor.get('name'))):
                        records.append({'id': actor['name'], 'title': actor['name'],
                                        'type': 'person', 'source': 'library',
                                        'art': {'thumb': actor.get('thumbnail', '')}})
        except (RpcError, KeyError, TypeError, ValueError):
            errors.add('people')
    return records, errors


def provider_record(item, source, kind):
    path = item.get('file') or ''
    parsed = urlsplit(path)
    params = parse_qs(parsed.query)
    relay = source == 'spotify' and kind == 'song' and parsed.scheme == 'http'
    if (parsed.scheme != 'plugin' and not relay) or parsed.fragment or kind not in SHAPES:
        raise ValueError('Unsupported provider path.')
    if any(len(values) != 1 for values in params.values()):
        raise ValueError('Duplicate provider arguments are unsupported.')
    if relay:
        match = re.fullmatch(r'/track/([A-Za-z0-9]{22})/[1-9][0-9]*ms\.xwav', parsed.path)
        if (not match or parsed.query or parsed.port is None or not 1024 <= parsed.port <= 65535
                or parsed.netloc != '127.0.0.1:' + str(parsed.port)):
            raise ValueError('Unsupported Spotify relay.')
        ident = match[1]
    elif source == 'spotify':
        if parsed.netloc != 'plugin.audio.spotifykodiconnect' or parsed.path not in ('', '/'):
            raise ValueError('Unsupported Spotify provider.')
        action, key = {'song': (('play_in_queue',), 'track'), 'album': (('browse_album',), 'albumid'),
                       'artist': (ARTIST_ROUTES, 'artistid')}[kind]
        if params.get('action', [''])[0] not in action or len(params.get(key, [])) != 1:
            raise ValueError('Unsupported Spotify route.')
        ident = spotify_id(params[key][0])
        if kind == 'song':
            required = {'ms', 'position', 'list'}
            if not required.issubset(params):
                raise ValueError('The Spotify song lacks queue fields.')
            if (not re.fullmatch(r'[1-9][0-9]*', params['ms'][0])
                    or not re.fullmatch(r'[0-9]+', params['position'][0])):
                raise ValueError('Invalid Spotify queue position or duration.')
        path = 'plugin://plugin.audio.spotifykodiconnect/?' + urlencode(params, doseq=True)
    elif source == 'plex':
        if (parsed.netloc != 'plugin.video.plexkodiconnect' or parsed.path != '/starlight/item'
                or set(params) != {'rating_key'} or kind not in ('movie', 'tvshow', 'episode')):
            raise ValueError('Unsupported Plex info route.')
        ident = params['rating_key'][0]
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', ident):
            raise ValueError('Invalid Plex rating key.')
        path = PKC + 'item?' + urlencode({'rating_key': ident})
    else:
        raise ValueError('Unknown provider.')
    return {'id': ident, 'title': item.get('title') or item.get('label') or '',
            'source': source, 'type': kind, 'path': path, 'art': item.get('art') or {},
            'artist': item.get('artist') or [], 'album': item.get('album') or '',
            'duration': item.get('duration', 0), 'year': item.get('year', 0)}


def provider_rows(query, source, kind, current):
    """Records and errors for one provider source. Runs on a worker thread."""
    records, errors = [], set()
    if not current():
        return records, errors
    try:
        items = (spotify_search(kind, query, current) if source == 'spotify' else
                 pages('Files.GetDirectory', 'files', {
                     'directory': PKC + 'search?' + urlencode({'query': query}),
                     'media': 'video', 'properties': ['title', 'artist', 'year', 'art']}, current))
        for item in items:
            try:
                records.append(provider_record(item, source, kind or item.get('type', 'movie')))
            except (ValueError, KeyError, TypeError):
                errors.add(source)
    except (RpcError, TypeError, ValueError):
        errors.add(source)
    return records, errors


def collect_providers(query, spotify, plex, current):
    records, errors = [], set()
    sources = []
    if spotify and xbmc.getCondVisibility('System.HasAddon(plugin.audio.spotifykodiconnect)'):
        sources.extend(('spotify', kind) for kind in ('song', 'album', 'artist'))
    if plex and xbmc.getCondVisibility('System.HasAddon(plugin.video.plexkodiconnect)'):
        sources.append(('plex', None))
    if len(sources) == 1:
        results = [provider_rows(query, *sources[0], current)]
    elif sources:
        # Provider plugins answer slowly and independently, so the sources run in parallel.
        # Results merge in source order, so the output never depends on thread timing.
        # A local import keeps concurrent.futures out of search.select.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(sources))) as pool:
            results = list(pool.map(lambda pair: provider_rows(query, pair[0], pair[1], current), sources))
    else:
        results = []
    for more, failed in results:
        records.extend(more)
        errors |= failed
    return records, errors


def target(args):
    window = positive_id(args.get('window', '11101'))
    control = positive_id(args.get('control', '510'))
    if window > 99999 or control > 99999:
        raise ValueError('The window or control ID exceeds the supported range.')
    return window, control


def list_item(record):
    kind = record['type']
    label = 'Spotify' if record['source'] == 'spotify' else 'Plex' if record['source'] == 'plex' else 'Library'
    label += ' · ' + kind.title()
    if record.get('artist'):
        label += ' · ' + join_names(record['artist'])
    item = xbmcgui.ListItem(record['title'], label, path=record.get('path', ''), offscreen=True)
    item.setArt(record.get('art') or {})
    item.setProperty(PREFIX + 'Record', json.dumps(record, ensure_ascii=False, sort_keys=True))
    for key, value in (('Type', kind), ('Source', record['source']), ('Shape', SHAPES[kind])):
        item.setProperty(PREFIX + key, value)
    # Native info dialogs need a database type and ID, even for script lists.
    if kind in VIDEO and record['source'] == 'library':
        tag = item.getVideoInfoTag()
        tag.setTitle(record['title'])
        tag.setMediaType(kind)
        tag.setDbId(positive_id(record['id']))
        tag.setYear(record.get('year', 0))
    elif kind == 'song':
        tag = item.getMusicInfoTag()
        tag.setMediaType('song')
        tag.setTitle(record['title'])
        tag.setArtist(join_names(record.get('artist')))
        tag.setAlbum(record.get('album', ''))
        tag.setDuration(record.get('duration', 0))
    return item


def recent_queries(window):
    try:
        recent = json.loads(window.getProperty(PREFIX + 'Recent') or '[]')
    except ValueError:
        return []
    return recent if isinstance(recent, list) else []


def run(args):
    if set(args) - {'request', 'spotify', 'plex'}:
        raise ValueError('Unknown search argument.')
    token = args.get('request')
    if (not isinstance(token, str) or len(token) > 64
            or not re.fullmatch(r'[0-9]+\.[1-9][0-9]*', token)):
        raise ValueError('A valid search request token is required.')
    for flag in ('spotify', 'plex'):
        if flag in args and args[flag] not in ('true', 'false'):
            raise ValueError('Search provider flags accept true or false.')
    win = home()
    raw_query = win.getProperty(PREFIX + 'Query')
    query = raw_query.strip()
    current = lambda: (win.getProperty(PREFIX + 'Request') == token
                       and win.getProperty(PREFIX + 'Query') == raw_query)
    response = PREFIX + 'Response.' + token
    rows, errors = rank('', []), set()
    complete = False

    def stage(done):
        if not current():
            return False
        payload = {
            'rows': {name: rows[name][:20 if name == 'top' else 100] for name in ROWS},
            'counts': {name: len(rows[name]) for name in ROWS},
            'errors': sorted(errors), 'done': done,
        }
        publish(win, response, json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return current()

    try:
        if not current():
            return
        if len(raw_query) > 256:
            raise ValueError('Search queries must contain at most 256 characters.')
        if not words(query):
            complete = stage(True)
            return
        # The skin owns live state. Every worker writes only a generation slot.
        # A Recent query is complete, so only typed queries wait out the keystroke debounce.
        if (raw_query not in recent_queries(win) and xbmc.Monitor().waitForAbort(.15)) or not current():
            return
        records, errors = collect(query, False, False, current)
        if not current():
            return
        rows = rank(query, records)
        if not stage(False):
            return
        more, failed = collect_providers(query, args.get('spotify', 'true') == 'true',
                                        args.get('plex', 'false') == 'true', current)
        actors, missed = people(query, current, rest=True)
        if current():
            if more or actors:
                rows = rank(query, records + actors + more)
            errors |= failed | missed
            complete = stage(True)
    except Exception:
        # A terminal error lets the owner finish the current Busy state.
        errors.add('helper')
        complete = stage(True)
        raise
    finally:
        if not complete or not current():
            win.clearProperty(response)


def native_info(record):
    kind, ident = record['type'], positive_id(record['id'])
    fields = ['title', 'plot', 'runtime', 'genre', 'cast', 'playcount', 'file', 'art', 'rating']
    fields += (['resume', 'season', 'episode', 'showtitle', 'tvshowid'] if kind == 'episode' else
               ['year', 'episode', 'watchedepisodes'] if kind == 'tvshow' else ['year', 'resume', 'trailer'])
    method = {'movie': 'Movie', 'tvshow': 'TVShow', 'episode': 'Episode'}[kind]
    details = rpc('VideoLibrary.Get' + method + 'Details', **{kind + 'id': ident},
                  properties=fields)[kind + 'details']
    item = list_item(record)
    item.setArt(details.get('art') or {})
    if kind == 'movie':
        path = 'videodb://movies/titles/' + str(ident) + '/'
    elif kind == 'tvshow':
        path = 'videodb://tvshows/titles/' + str(ident) + '/'
    else:
        path = ('videodb://tvshows/titles/' + str(positive_id(details['tvshowid'])) + '/'
                + str(details['season']) + '/' + str(ident) + '/')
    item.setPath(path)
    tag = item.getVideoInfoTag()
    for setter, key in ((tag.setTitle, 'title'), (tag.setPlot, 'plot'),
                        (tag.setDuration, 'runtime'), (tag.setGenres, 'genre'),
                        (tag.setYear, 'year'), (tag.setRating, 'rating'),
                        (tag.setPlaycount, 'playcount'), (tag.setTrailer, 'trailer'),
                        (tag.setTvShowTitle, 'showtitle'), (tag.setSeason, 'season'),
                        (tag.setEpisode, 'episode'), (tag.setFilenameAndPath, 'file')):
        if key in details:
            setter(details[key])
    tag.setCast([xbmc.Actor(name=actor.get('name', ''), role=actor.get('role', ''),
                           order=actor.get('order', -1), thumbnail=actor.get('thumbnail', ''))
                 for actor in details.get('cast', [])])
    resume = details.get('resume') or {}
    if resume:
        tag.setResumePoint(resume.get('position', 0), resume.get('total', 0))
    xbmcgui.Dialog().info(item)


def activate(record):
    kind, source = record['type'], record['source']
    if source in ('spotify', 'plex'):
        safe = provider_record({'file': record['path'], 'title': record['title']}, source, kind)
        path = safe['path']
        if source == 'spotify' and kind == 'song':
            item = list_item(record)
            item.setPath(path)
            if path.startswith('http://'):
                item.setMimeType('audio/x-wav')
                item.setContentLookup(False)
            playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
            playlist.clear()
            playlist.add(path, item)
            xbmc.Player().play(playlist, startpos=0)
        elif source == 'plex':
            xbmc.executebuiltin('RunPlugin(' + path + ')')
        else:
            target_window = 'Music'
            # Provider validation restricts the host, scheme and action.
            if any(char in path for char in '\r\n"'):
                raise ValueError('Invalid provider path.')
            xbmc.executebuiltin('ActivateWindow(' + target_window + ',"' + path + '",return)')
        return
    if source != 'library':
        raise ValueError('Unknown result source.')
    if kind == 'person':
        # A native actor filter needs no remote metadata dependency.
        rule = {'rules': {'and': [{'field': 'actor', 'operator': 'is', 'value': [record['title']]}]}, 'type': 'movies'}
        path = 'videodb://movies/titles/?xsp=' + quote(json.dumps(rule), safe='')
        xbmc.executebuiltin('ActivateWindow(Videos,"' + path + '",return)')
    elif kind == 'genre':
        media, ident = record['id'].split(':', 1)
        ident = positive_id(ident)
        if media == 'music':
            music_window('musicdb://genres/' + str(ident) + '/')
        elif media in ('movie', 'tvshow'):
            xbmc.executebuiltin('ActivateWindow(Videos,"videodb://' +
                               ('movies' if media == 'movie' else 'tvshows') + '/genres/' + str(ident) + '/",return)')
        else:
            raise ValueError('Unknown genre source.')
    else:
        ident = positive_id(record['id'])
        if kind == 'song':
            rpc('Player.Open', item={'songid': ident})
        elif kind in ('album', 'artist'):
            music_window('musicdb://' + kind + 's/' + str(ident) + '/')
        elif kind == 'set':
            xbmc.executebuiltin('ActivateWindow(Videos,"videodb://movies/sets/' + str(ident) + '/",return)')
        elif kind in VIDEO:
            native_info(record)
        else:
            raise ValueError('Unknown result type.')


def select(args):
    if set(args) - {'window', 'control'}:
        raise ValueError('Unknown selection argument.')
    _, control = target(args)
    raw = xbmc.getInfoLabel(f'Container({control}).ListItem.Property({PREFIX}Record)')
    if not raw:
        return
    record = json.loads(raw)
    activate(record)
    win = home()
    query = win.getProperty(PREFIX + 'Query')
    if query:
        recent = json.loads(win.getProperty(PREFIX + 'Recent') or '[]')
        recent = [query] + [value for value in recent if value != query]
        publish(win, PREFIX + 'Recent', json.dumps(recent[:10], ensure_ascii=False))
