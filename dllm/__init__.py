# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
__version__ = "0.48.25"

# Canal: «release» solo en el paquete que construye el flujo de publicación (scripts/build_package.py con DLLM_RELEASE=1 escribe _channel.py);
# el código de main y cualquier otro paquete son versiones en desarrollo (beta): pueden tener fallos.
try:
    from ._channel import CHANNEL
except ImportError:
    CHANNEL = "dev"


def is_release():
    return CHANNEL == "release"


def version_label():
    """«0.48.25» o, si no es una release, «0.48.25 (en desarrollo)»."""
    return __version__ if is_release() else f"{__version__} (en desarrollo)"


# Avisos legales apropiados (GNU AGPL v3, secciones 5.d, 7.b y 13). Ver NOTICE.
# Quien distribuya una versión modificada debe conservar ATTRIBUTION y apuntar SOURCE_URL a su propio código.
ATTRIBUTION = "DLLM — idea original y desarrollo inicial de David Serrano Hernando"
COPYRIGHT = "Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM"
LICENSE_ID = "AGPL-3.0-or-later"
SOURCE_URL = "https://github.com/dasehe/dllm"


def legal_notice():
    """Avisos legales completos (autoría, copyright, licencia, código fuente): `dllm about` y «Acerca de» del panel."""
    return (f"{ATTRIBUTION}\n{COPYRIGHT}\nSoftware libre bajo licencia GNU {LICENSE_ID}, SIN NINGUNA GARANTÍA.\n"
            f"Código fuente: {SOURCE_URL}")


def short_notice():
    """Línea breve para la salida habitual (versión, arranque, asistente): remite a los avisos completos."""
    return f"Software libre bajo licencia GNU {LICENSE_ID}, sin garantía · código fuente: {SOURCE_URL} · autoría: dllm about"
