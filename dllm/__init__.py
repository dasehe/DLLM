# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
__version__ = "0.49.0"

# Canal: «release» solo en el paquete que construye el flujo de publicación (scripts/build_package.py con DLLM_RELEASE=1 escribe _channel.py);
# el código de main y cualquier otro paquete son versiones en desarrollo (Dev): pueden tener fallos.
try:
    from ._channel import CHANNEL
except ImportError:
    CHANNEL = "dev"


def is_release():
    return CHANNEL == "release"


def version_label():
    """«0.49.0» o, si no es una release, «0.49.0 (Dev)»."""
    return __version__ if is_release() else f"{__version__} (Dev)"


# Avisos legales apropiados (GNU AGPL v3, secciones 5.d, 7.b y 13). Ver NOTICE.
# Quien distribuya una versión modificada debe conservar ATTRIBUTION y apuntar SOURCE_URL a su propio código.
ATTRIBUTION = "DLLM — original idea and initial development by David Serrano Hernando"
COPYRIGHT = "Copyright (C) 2026 David Serrano Hernando and DLLM contributors"
LICENSE_ID = "AGPL-3.0-or-later"
SOURCE_URL = "https://github.com/dasehe/dllm"


def legal_notice():
    """Avisos legales completos (autoría, copyright, licencia, código fuente): `dllm about` y «Acerca de» del panel."""
    return (f"{ATTRIBUTION} {COPYRIGHT} Free software under the GNU "
            f"{LICENSE_ID} license, WITHOUT ANY WARRANTY. Source code: {SOURCE_URL}")


def short_notice():
    """Línea breve para la salida habitual (versión, arranque, asistente): remite a los avisos completos."""
    return f"Free software under the GNU {LICENSE_ID} license, without warranty · source code: {SOURCE_URL} · authorship: dllm about"
