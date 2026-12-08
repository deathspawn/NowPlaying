###
# Copyright (c) 2026, poxifide
# Copyright (c) 2026, Gemini
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
#   * Redistributions of source code must retain the above copyright notice,
#     this list of conditions, and the following disclaimer.
#   * Redistributions in binary form must reproduce the above copyright notice,
#     this list of conditions, and the following disclaimer in the
#     documentation and/or other materials provided with the distribution.
#   * Neither the name of the author of this software nor the name of
#     contributors to this software may be used to endorse or promote products
#     derived from this software without specific prior written consent.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED.  IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

###

from supybot import conf, registry

try:
    from supybot.i18n import PluginInternationalization
    _ = PluginInternationalization('NowPlaying')
except Exception:
    # Fallback when running without the Supybot/Limnoria i18n module.
    _ = lambda x: x


class Backend(registry.OnlySomeStrings):
    """Supported scrobble tracking backends."""
    validStrings = ['libre', 'listenbrainz', 'lastfm']


class UrlBackend(registry.OnlySomeStrings):
    """Supported track link resolution backends."""
    validStrings = ['youtube', 'musiclink', 'musicbrainz']


def configure(advanced):
    conf.registerPlugin('NowPlaying', True)


NowPlaying = conf.registerPlugin('NowPlaying')

conf.registerGlobalValue(
    NowPlaying,
    'defaultBackend',
    Backend(
        'listenbrainz',
        """Default scrobble backend ('libre', 'listenbrainz', or 'lastfm') when unset.""",
    ),
)
conf.registerGlobalValue(
    NowPlaying,
    'urlBackend',
    UrlBackend(
        'youtube',
        """Primary track URL resolver ('youtube', 'musiclink', or 'musicbrainz').
        Defaults to 'youtube'; 'musiclink' is only used if selected here or as a
        last-resort fallback when other resolvers fail.""",
    ),
)
conf.registerGlobalValue(
    NowPlaying,
    'youtubeApiKey',
    registry.String(
        '',
        """YouTube Data API v3 key for YouTube Music track link lookups.""",
        private=True,
    ),
)
conf.registerGlobalValue(
    NowPlaying,
    'musiclinkApiKey',
    registry.String(
        '',
        """API key for MusicLink (musiclink.one) universal track links (300 calls/month free tier).""",
        private=True,
    ),
)
conf.registerGlobalValue(
    NowPlaying,
    'libreApiKey',
    registry.String(
        '',
        """Optional API key for Libre.fm calls via pylast.""",
        private=True,
    ),
)
conf.registerGlobalValue(
    NowPlaying,
    'libreApiSecret',
    registry.String(
        '',
        """Optional API secret for Libre.fm calls via pylast.""",
        private=True,
    ),
)
conf.registerGlobalValue(
    NowPlaying,
    'lastfmApiKey',
    registry.String(
        '',
        """API key for Last.fm calls via pylast.""",
        private=True,
    ),
)
conf.registerGlobalValue(
    NowPlaying,
    'lastfmApiSecret',
    registry.String(
        '',
        """Optional API secret for Last.fm calls via pylast.""",
        private=True,
    ),
)

# vim:set shiftwidth=4 tabstop=4 expandtab textwidth=79:
