# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Instaladores de una sola orden: sintaxis y contrato mínimo (la ejecución completa necesita red y se prueba a mano)."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


class OneLiners(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bash"), "sin bash")
    def test_sh_sintaxis(self):
        for f in ("install.sh", "instalar-ubuntu.sh"):
            r = subprocess.run(["bash", "-n", str(SCRIPTS / f)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, f + r.stderr)

    def test_contrato(self):
        sh = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        ps = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
        for txt in (sh, ps):
            self.assertIn("SPDX-License-Identifier: AGPL-3.0-or-later", txt)
            self.assertIn("codeload.github.com", txt)          # descarga sin git
            self.assertIn("build_package.py", txt)
            self.assertIn("DLLM_LANG", txt)
            self.assertNotIn("http://", txt)                    # solo HTTPS
        self.assertIn("Authorization: token", sh)              # token en cabecera, nunca en la URL
        self.assertNotIn("@github.com", sh + ps)
        self.assertIn("winget install", ps)
        self.assertTrue(os.access(SCRIPTS / "install.sh", os.X_OK) or os.name == "nt")

    def test_install_sh_va_dentro_de_main(self):
        """0.48.30: con `curl | bash` en una terminal, `exec </dev/tty` dejaba a bash esperando el resto del script desde el teclado."""
        sh = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertIn("\nmain() {", sh)
        self.assertEqual(sh.rstrip().splitlines()[-1], 'main "$@"')
        self.assertLess(sh.index("\nmain() {"), sh.rindex("exec </dev/tty"))
        self.assertLess(sh.rindex("exec </dev/tty"), sh.rindex('\nmain "$@"'))

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "sin bash/pty")
    def test_exec_tty_dentro_de_funcion_no_se_cuelga_con_terminal_real(self):
        import pty
        import select
        import shlex
        import time

        def run(script):
            pid, fd = pty.fork()
            if pid == 0:
                os.execvp("bash", ["bash", "-c", f"printf '%s' {shlex.quote(script)} | bash -s"])
            out, t0 = b"", time.time()
            while time.time() - t0 < 4:
                if select.select([fd], [], [], 0.2)[0]:
                    try:
                        d = os.read(fd, 1024)
                    except OSError:
                        break
                    if not d:
                        break
                    out += d
                    if b"despues" in out:
                        break
            try:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
            except OSError:
                pass
            return out
        suelto = run("echo antes\nexec </dev/tty\necho despues\n")
        en_main = run("main() {\n echo antes\n exec </dev/tty\n echo despues\n}\nmain\n")
        self.assertNotIn(b"despues", suelto)      # el fallo que había: se queda esperando
        self.assertIn(b"despues", en_main)        # la forma corregida

    def test_install_ps1_no_se_fia_de_winget(self):
        """0.48.34: en un Windows recién instalado winget existe pero falla (0x8a15000f): se comprueba el resultado y hay descarga directa."""
        ps = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("--source winget", ps)                 # sin el origen msstore (pide aceptar condiciones)
        self.assertIn("$LASTEXITCODE -eq 0", ps)             # se mira si winget funcionó de verdad
        self.assertIn("function Install-PythonDirect", ps)   # plan B: instalador oficial de python.org
        self.assertIn("python-3.12.8-amd64.exe", ps)
        self.assertIn("Get-VCMissing", ps)                   # y para VC++: tras winget se vuelven a comprobar las DLL
        self.assertIn("aka.ms/vs/17/release/vc_redist.x64.exe", ps)

    @unittest.skipUnless(shutil.which("pwsh"), "sin PowerShell")
    def test_ps1_sintaxis(self):
        cmd = ("$e=$null;[System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$null,[ref]$e)|Out-Null;"
               "if($e){$e;exit 1}" % (SCRIPTS / "install.ps1"))
        r = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
