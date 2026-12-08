# NowPlaying (Limnoria Plugin)

A multi-backend scrobble and music stats plugin for [Limnoria](https://github.com/progval/Limnoria) supporting **ListenBrainz**, **Last.fm**, and **Libre.fm**.

## Features

* **Multi-Service Scrobbling:** Query now-playing and recently played tracks across `listenbrainz`, `lastfm`, and `libre`.
* **Rich Track Metadata:** Displays album titles, user play counts `(Plays: #)`, favorite/loved status (`♥`), and top genre/folksonomy tags enriched via MusicBrainz.
* **Configurable Track Links:** Resolves clickable track URLs using YouTube Music (`youtube`), MusicBrainz (`musicbrainz`), or MusicLink (`musiclink`) with automatic fallback.
* **Per-User Preferences:** Saves each IRC user's preferred scrobble service and username per network, and supports inline `[backend:]username` prefixes across commands.
* **Listening Profiles (`profile`):** Shows lifetime listens, current-month listens, monthly top artists, and all-time favorite artists.
* **Taste Compatibility (`compare`):** Calculates musical compatibility scores and shared favorite artists between two users—even across different scrobble services.

---

## Requirements

* Python 3.8+ and Limnoria
* Python packages installed in your bot's Python environment:
  ```bash
  pip install pylast pylistenbrainz google-api-python-client
  ```

---

## Installation

1. Copy the `NowPlaying` plugin folder (`__init__.py`, `config.py`, `plugin.py`) into your Limnoria bot's `plugins/` directory.
2. Load the plugin in IRC:
   ```text
   load NowPlaying
   ```

---

## Configuration

All configuration variables live under `supybot.plugins.NowPlaying`:

| Setting | Default | Description |
| :--- | :--- | :--- |
| `defaultBackend` | `listenbrainz` | Default scrobble backend (`libre`, `listenbrainz`, or `lastfm`) when a user hasn't set one. |
| `urlBackend` | `youtube` | Primary track link resolver (`youtube`, `musiclink`, or `musicbrainz`). Defaults to `youtube`; `musiclink` is only used if selected or as a last-resort fallback. |
| `youtubeApiKey` | `""` | YouTube Data API v3 key for YouTube Music links (`https://music.youtube.com/watch?v=...`). |
| `musiclinkApiKey` | `""` | Optional API key for [musiclink.one](https://musiclink.one/) universal track links. |
| `lastfmApiKey` | `""` | Last.fm API key (required to use the `lastfm` backend). |
| `lastfmApiSecret` | `""` | Optional Last.fm API secret. |
| `libreApiKey` | `""` | Optional Libre.fm API key (defaults to `librefm`). |
| `libreApiSecret` | `""` | Optional Libre.fm API secret (defaults to `librefm`). |

### Example Configuration Commands (in IRC)

```text
config supybot.plugins.NowPlaying.defaultBackend listenbrainz
config supybot.plugins.NowPlaying.urlBackend youtube
config supybot.plugins.NowPlaying.youtubeApiKey YOUR_YOUTUBE_API_KEY
config supybot.plugins.NowPlaying.lastfmApiKey YOUR_LASTFM_API_KEY
```

---

## Commands

### `setuser [--backend <libre|listenbrainz|lastfm>] [<[backend:]username>]`
Saves your preferred scrobble backend and username for the current IRC network. Calling `setuser` with no arguments displays your current saved setting and usage syntax.

```text
setuser deathspawn
setuser lastfm:poxifide
setuser --backend libre deathspawn
setuser
```

### `np [--backend <libre|listenbrainz|lastfm>] [<[backend:]username>]`
Displays your (or another user's) currently playing or most recently scrobbled track. You can pass an IRC nick (if they've used `setuser`), a literal username, or `backend:username`.

```text
np
np alice
np lastfm:poxifide
np --backend libre deathspawn
```

**Example Output:**
> ♫ **deathspawn** (*listenbrainz*) is now playing: **Dogs** by **Pink Floyd** from the album *Animals* ♥ (Plays: 14) (Tags: *progressive rock*, *classic rock*) https://music.youtube.com/watch?v=example123

### `profile [--backend <libre|listenbrainz|lastfm>] [<[backend:]username>]`
Displays lifetime listen count, current month listen count, top artists of the month, and all-time favorite artists.

```text
profile
profile alice
profile lastfm:poxifide
```

### `compare [--me <backend>] [--them <backend>] <[backend:]user1> [<[backend:]user2>]`
Compares music taste compatibility and shared favorite artists between two users. Omit `<user2>` to compare your saved account against another user.

```text
compare alice
compare lastfm:poxifide
compare alice bob
compare --me listenbrainz --them lastfm poxifide
```

---

## License

BSD 3-Clause License — see [LICENSE](LICENSE) for details.
