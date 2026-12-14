# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""One-command installers: syntax and minimal contract (the full run needs network and is tested by hand)."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


class OneLiners(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bash"), "no bash")
    def test_sh_syntax(self):
        for f in ("install.sh", "install-ubuntu.sh"):
            r = subprocess.run(["bash", "-n", str(SCRIPTS / f)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, f + r.stderr)

    def test_contract(self):
        sh = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        ps = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
        for txt in (sh, ps):
            self.assertIn("SPDX-License-Identifier: AGPL-3.0-or-later", txt)
            self.assertIn("codeload.github.com", txt)          # download without git
            self.assertIn("build_package.py", txt)
            self.assertIn("DLLM_LANG", txt)
            self.assertNotIn("http://", txt)                    # HTTPS only
        self.assertIn("Authorization: token", sh)              # token in a header, never in the URL
        self.assertNotIn("@github.com", sh + ps)
        self.assertIn("winget install", ps)
        self.assertTrue(os.access(SCRIPTS / "install.sh", os.X_OK) or os.name == "nt")

    def test_install_sh_runs_inside_main(self):
        """0.48.30: with `curl | bash` in a terminal, `exec </dev/tty` left bash waiting for the rest of the script from the keyboard."""
        sh = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
        self.assertIn("\nmain() {", sh)
        self.assertEqual(sh.rstrip().splitlines()[-1], 'main "$@"')
        self.assertLess(sh.index("\nmain() {"), sh.rindex("exec </dev/tty"))
        self.assertLess(sh.rindex("exec </dev/tty"), sh.rindex('\nmain "$@"'))

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "no bash/pty")
    def test_exec_tty_inside_a_function_does_not_hang_with_a_real_terminal(self):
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
                    if b"after" in out:
                        break
            try:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
            except OSError:
                pass
            return out
        loose = run("echo before\nexec </dev/tty\necho after\n")
        in_main = run("main() {\n echo before\n exec </dev/tty\n echo after\n}\nmain\n")
        self.assertNotIn(b"after", loose)      # the bug there was: it keeps waiting
        self.assertIn(b"after", in_main)        # the corrected form

    def test_install_ps1_does_not_trust_winget(self):
        """0.48.34: on a freshly installed Windows winget exists but fails (0x8a15000f): the result is checked and there is a direct download."""
        ps = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("--source winget", ps)                 # without the msstore source (it asks to accept terms)
        self.assertIn("$LASTEXITCODE -eq 0", ps)             # check whether winget really worked
        self.assertIn("function Install-PythonDirect", ps)   # plan B: official installer from python.org
        self.assertIn("python-3.12.8-amd64.exe", ps)
        self.assertIn("Get-VCMissing", ps)                   # and for VC++: after winget the DLLs are checked again
        self.assertIn("aka.ms/vs/17/release/vc_redist.x64.exe", ps)

    @unittest.skipUnless(shutil.which("pwsh"), "no PowerShell")
    def test_ps1_syntax(self):
        cmd = ("$e=$null;[System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$null,[ref]$e)|Out-Null;"
               "if($e){$e;exit 1}" % (SCRIPTS / "install.ps1"))
        r = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
