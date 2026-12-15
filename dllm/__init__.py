# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
__version__ = "0.49.36"

# Channel: "release" only in the package built by the publishing flow (scripts/build_package.py with DLLM_RELEASE=1 writes _channel.py);
# the code on main and any other package are development versions (Dev): they may have bugs.
try:
    from ._channel import CHANNEL
except ImportError:
    CHANNEL = "dev"


def is_release():
    return CHANNEL == "release"


def version_label():
    """"0.49.36" or, if it is not a release, "0.49.36 (Dev)"."""
    return __version__ if is_release() else f"{__version__} (Dev)"


# Appropriate legal notices (GNU AGPL v3, sections 5.d, 7.b and 13). See NOTICE.
# Anyone who distributes a modified version must keep ATTRIBUTION and point SOURCE_URL to their own source code.
ATTRIBUTION = "DLLM — original idea and initial development by David Serrano Hernando"
COPYRIGHT = "Copyright (C) 2026 David Serrano Hernando and DLLM contributors"
LICENSE_ID = "AGPL-3.0-or-later"
SOURCE_URL = "https://github.com/dasehe/dllm"


def legal_notice():
    """Full legal notices (authorship, copyright, license, source code): `dllm about` and the panel's "About"."""
    return (f"{ATTRIBUTION}\n{COPYRIGHT}\nFree software under the GNU {LICENSE_ID} license, WITHOUT ANY WARRANTY.\n"
            f"Source code: {SOURCE_URL}")


def short_notice():
    """Short line for the usual output (version, startup, wizard): points to the full notices."""
    return f"Free software under the GNU {LICENSE_ID} license, without warranty · source code: {SOURCE_URL} · authorship: dllm about"
