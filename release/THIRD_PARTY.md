# Windows distribution components

FetchDock: AGPL-3.0-or-later. Application source and build scripts are included in the source asset for the matching [FetchDock release](https://github.com/shanhaiguanwu/FetchDock/releases).

| Component | Version | License / source |
| --- | --- | --- |
| CPython | 3.13.3 | Python Software Foundation license; https://www.python.org/downloads/release/python-3133/ |
| Tcl/Tk | 8.6 | Tcl/Tk licenses; https://www.tcl.tk/software/tcltk/ |
| pycryptodome | 4.2.0 | BSD / public-domain components, see licenses/pycryptodome/; https://github.com/Legrandin/pycryptodome |
| PyInstaller bootloader | 6.22.3 | GPL with the PyInstaller bootloader exception; https://github.com/pyinstaller/pyinstaller/tree/v6.22.3 |
| cffi / pycparser | 2.1.1 / 3.12 in the optional TLS bundle | MIT / BSD; see wheel licenses in tls-backend.zip; https://github.com/python-cffi/cffi and https://github.com/eliben/pycparser |
| Optional TLS backend | curl_cffi 0.17.0 / certifi 2026.11.20 | See wheel licenses in tls-backend.zip; https://github.com/lexiforest/curl_cffi and https://github.com/certifi/python-certifi |
| FFmpeg and ffprobe | 9.0.2 Gyan Essentials | GPLv3 build; bin/FFmpeg-LICENSE.txt; https://github.com/GyanD/codexffmpeg/releases/tag/9.0.2 ; upstream source https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz |
| yt-dlp Windows executable | 2026.10.26 | Bundled executable GPLv3+; application Unlicense; bin/yt-dlp-LICENSE.txt and bin/yt-dlp-THIRD_PARTY_LICENSES.txt; https://github.com/yt-dlp/yt-dlp/releases/tag/2026.10.26 |
| LinkSwift and extension dependencies | fixed bundled versions | See ATTRIBUTION.md and browser_ext/THIRD_PARTY.md |

The video tools are unmodified upstream binaries. Their release pages contain source references and build information. The application license does not replace third-party licenses. The installer does not include user cookies, API tokens, local settings, download history or test downloads.
