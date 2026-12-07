# Packaging (borradores)

| Formato | Fichero | Estado |
|---|---|---|
| `.deb` (Debian/Ubuntu) | `deb/build-deb.sh` | **Probado**: se construye, `dpkg-deb -I/-c` correcto y `dllm --version` funciona al extraerlo. No se ha instalado con `apt`. |
| Docker | `docker/Dockerfile`, `docker/compose.yml` | **Sin probar** (no hay Docker en el entorno de desarrollo). |
| Scoop (Windows) | `windows/scoop-dllm.json` | **Sin probar**; hay que rellenar el `hash` de la release. |
| winget | `windows/winget/` | **Sin probar**; hay que rellenar `InstallerSha256`. |

Los tres últimos son punto de partida: no los publiques sin probarlos. La instalación recomendada sigue siendo
`scripts/install.sh` / `scripts/install.ps1`.
