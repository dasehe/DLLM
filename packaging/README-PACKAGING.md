# Packaging (drafts)

| Format | File | Status |
|---|---|---|
| `.deb` (Debian/Ubuntu) | `deb/build-deb.sh` | **Tested**: it builds, `dpkg-deb -I/-c` is correct and `dllm --version` works once extracted. Not installed with `apt` yet. |
| Docker | `docker/Dockerfile`, `docker/compose.yml` | Draft; status in `docs/ROADMAP.md`. |
| Scoop (Windows) | `windows/scoop-dllm.json` | Draft; the release `hash` must be filled in. |
| winget | `windows/winget/` | Draft; `InstallerSha256` must be filled in. |

The last three are a starting point: do not publish them without testing. The recommended installation is still
`scripts/install.sh` / `scripts/install.ps1`.
