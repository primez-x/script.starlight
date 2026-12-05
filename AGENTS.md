# Starlight helpers

- `service.py`: Kodi service loop: theme state, music queue monitor, warm NotifyAll commands, and Home board expiry on Kodi library changes and playback stop. The service sets the Home property `Starlight.Service` only while the service listens, so the skin sends `RunScript` when the property is empty, and runs one `config.repair` at start.
- `default.py`: argument router for skin actions.
- `resources/lib/`: queue, music actions, search, and shared Kodi boundaries.
- `tests/`: standard-library tests with small Kodi fakes.
- Write original code from approved Starlight contracts and official Kodi APIs.
- Keep provider credentials inside the provider add-ons.
- Keep queue ownership with Kodi and the music provider.
- Keep hub settings in native skin strings and booleans.
- Search accepts a required request token plus optional Spotify and Plex flags. The skin owns Query, Request, Busy, and visible results.
- Search workers stage rows, total counts, errors, and done in `Starlight.Search.Response.<request>`. Clear only the superseded worker response slot.
- License: GPL-2.0-or-later (`LICENSE.txt`).

## Verify

- Run `python3 -m unittest discover -s tests`.
- Run `python3 -m compileall -q default.py service.py resources/lib tests`.
- Run `git diff --check`.
- Verify real playback only with explicit device authorization.

## Publish

- Follow `https://github.com/primez-x/kodi.addons/blob/main/VERSIONING.md`.
- Raise one version component per release. Reset later components to zero.
- Add release news with the new version on the first line.
- Preserve `.githooks/publish_check.py` as a verbatim copy of the shared validator.
- Enable the hook with `git config core.hooksPath .githooks`.
- Run configured tests before a publish. The hook checks committed exports.
