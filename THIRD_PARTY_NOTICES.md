# DiscFoundry Third-Party Notices

This file identifies major third-party software and services used by DiscFoundry.
It is a practical index, not a replacement for the license text distributed
with each component. The exact licenses of a container image depend on the
versions, Ubuntu packages, codecs, and build options included in that image.

## DiscFoundry

DiscFoundry is copyright (c) 2026 ValenForge and is licensed under the Mozilla
Public License 2.0. The license text is in [`LICENSE.md`](LICENSE.md).

Source repository: <https://github.com/valenforge/discfoundry>

## Bundled or invoked software

### MakeMKV

DiscFoundry invokes `makemkvcon` for optical-media scanning and extraction. MakeMKV
is proprietary software distributed by GuinpinSoft Inc. MakeMKV's own license,
terms of use, beta-key terms, and any applicable packaging terms govern the
MakeMKV components. See <https://www.makemkv.com/>.

Native users install MakeMKV separately. The Docker image installs MakeMKV
packages through the configured Ubuntu/PPA packaging sources; distributors must
verify that redistribution is permitted for the exact package and image being
distributed.

### HandBrake

DiscFoundry invokes `HandBrakeCLI` for transcoding. HandBrake's source and
third-party components are covered by the licenses described by the HandBrake
project. See:

- <https://handbrake.fr/docs/license.html>
- <https://github.com/HandBrake/HandBrake/blob/master/LICENSE>
- <https://github.com/HandBrake/HandBrake/blob/master/THANKS>

### FFmpeg

DiscFoundry invokes `ffprobe` and, for some evidence workflows, `ffmpeg`. FFmpeg
is generally distributed under LGPL 2.1 or later, with optional components that
may be GPL or have other licenses. The exact obligations depend on the build.
See <https://ffmpeg.org/legal.html> and the license files included with the
installed Ubuntu packages.

### Ubuntu and system packages

The Docker image is based on Ubuntu and installs system packages including
FFmpeg, HandBrake, MakeMKV, udev, D-Bus, and notification utilities. Each
package may carry its own copyright and license notices. Ubuntu package license
information is available at <https://packages.ubuntu.com/> and in the package
documentation under `/usr/share/doc` inside the image.

## Metadata and service providers

### TMDB

DiscFoundry uses The Movie Database API when configured by the user. This product
uses the TMDB API but is not endorsed or certified by TMDB. TMDB attribution and
API terms are available at:

- <https://developer.themoviedb.org/docs/faq>
- <https://www.themoviedb.org/api-terms-of-use>
- <https://www.themoviedb.org/about/logos-attribution>

### TVDB

TVDB is an optional provider for TV-series cross-checking and episode catalogs.
TVDB account, API, branding, and attribution terms apply to the user's API
account and use. See <https://thetvdb.com/>.

### OMDb API

OMDb is an optional title/year and IMDb-evidence provider. OMDb API terms and
the restrictions associated with the user's API key apply. See
<https://www.omdbapi.com/>.

### OpenSubtitles

OpenSubtitles is an optional source of subtitle evidence. OpenSubtitles API
terms, application-key requirements, and any user-agent requirements apply. See
<https://www.opensubtitles.com/docs/api>.

### TheDiscDb

TheDiscDb is an external, community-built catalog of DVD, Blu-ray, and UHD disc
layouts. DiscFoundry uses its public read-only GraphQL endpoint to compare MakeMKV
playlists with cataloged movie features and TV episode assignments after a TMDB
match. DiscFoundry sends the TMDB ID for the lookup; it does not upload media files
or scan logs during normal identification.

TheDiscDb's service availability, website terms, contribution requirements, and
catalog data terms apply to use of the service. It currently provides no public
write API; contributions must be made through its browser workflow. See:

- <https://thediscdb.com/>
- <https://thediscdb.com/about>
- <https://thediscdb.com/help/contributing>

### Jellyfin

Jellyfin is an optional media-server integration. DiscFoundry is not affiliated
with or endorsed by Jellyfin. See <https://jellyfin.org/>.

## Python dependencies

DiscFoundry also depends on open-source Python packages declared in
[`pyproject.toml`](pyproject.toml), including FastAPI, SQLAlchemy, Pydantic,
Pillow, ImageHash, Requests, Typer, Uvicorn, and their transitive dependencies.
Their license metadata is distributed with the installed Python packages. A
redistributor should generate and ship a complete dependency license report for
the exact lockfile and image being distributed.

## Redistribution note

Keeping this file and the project's license files is not by itself a complete
compliance determination. Before distributing a Docker image or modified
binary, verify the exact third-party package licenses, source-code obligations,
codec configuration, trademark rules, and any proprietary-tool redistribution
permissions.
