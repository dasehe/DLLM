# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Installing DLLM on the physical host of a virtual machine from the panel (cooling-only mode): validation, candidates, the SSH session, what runs on the host and the password never leaking."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from dllm import config, hostsetup  # noqa: E402

PW = "S3cr3t-pw-zzz"


class Validate(unittest.TestCase):
    def test_good_and_bad_input(self):
        hostsetup.validate("192.0.2.250", "root", "host-a", own="192.0.2.153")
        for ip, user, name, why in (("nope", "root", None, "IPv4"), ("300.1.1.1", "root", None, "IPv4"), ("127.0.0.1", "root", None, "this computer"),
                                    ("192.0.2.153", "root", None, "this computer"), ("192.0.2.2", "ro ot", None, "user"), ("192.0.2.2", "root; rm -rf /", None, "user"),
                                    ("192.0.2.2", "root", "bad name;", "name"), ("192.0.2.2", "", None, "user")):
            with self.assertRaises(ValueError, msg=(ip, user)) as cm:
                hostsetup.validate(ip, user, name, own="192.0.2.153")
            self.assertIn(why, str(cm.exception))


class Candidates(unittest.TestCase):
    def test_proxmox_hosts_of_the_subnet_and_the_gateway(self):
        probe = lambda ip, port: ip in ("192.0.2.252", "192.0.2.250") and port == 8006
        out = hostsetup.candidates(own="192.0.2.153", probe=probe, gw=lambda: "192.0.2.1")
        self.assertEqual(sorted(x["ip"] for x in out if x["kind"] == "proxmox"), ["192.0.2.250", "192.0.2.252"])
        self.assertEqual(out[-1], {"ip": "192.0.2.1", "kind": "gateway"})
        self.assertNotIn("192.0.2.153", [x["ip"] for x in out])

    def test_a_gateway_that_is_also_proxmox_is_listed_once(self):
        out = hostsetup.candidates(own="10.0.0.5", probe=lambda ip, port: ip == "10.0.0.1", gw=lambda: "10.0.0.1")
        self.assertEqual(out, [{"ip": "10.0.0.1", "kind": "proxmox"}])


class OnTheHost(unittest.TestCase):
    CODE = config.encode_join({"secret": "clustersecret", "orch": "192.0.2.153", "beacon": 50999, "name": "orch"})

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"DLLM_HOME": self.tmp})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        root = mock.patch.object(hostsetup.os, "geteuid", return_value=0, create=True)
        root.start()
        self.addCleanup(root.stop)
        from dllm import installer
        self.inst = mock.patch.multiple(installer, install_program=mock.Mock(return_value=Path(self.tmp) / "dllm.pyz"),
                                        install_service=mock.Mock(return_value={"ok": True, "kind": "systemd", "note": "installed as a system service (runs as root)"}))
        self.inst.start()
        self.addCleanup(self.inst.stop)

    def test_it_writes_a_cooling_only_node_that_lends_nothing_and_joins_the_cluster(self):
        r = hostsetup.cooling_host(self.CODE, "host-b")
        self.assertTrue(r["ok"], r)
        c = config.load()
        a = c["agent"]
        self.assertEqual((c["role"], c["secret"], c["name"]), ("node", "clustersecret", "host-b"))
        self.assertTrue(a["cooling_only"])
        self.assertFalse(a["auto_update"])                                  # the orchestrator must not try to update llama.cpp on a host without it
        self.assertEqual(a["announce_to"], ["192.0.2.153:50999"])
        self.assertEqual(a["allow_ip"], ["192.0.2.153", "127.0.0.1"])
        self.assertIn("--cooling-only", config.agent_argv(c))

    def test_it_never_overwrites_another_installation_but_updates_its_own(self):
        config.save(dict(config.default("orchestrator"), secret="x", name="n"))
        r = hostsetup.cooling_host(self.CODE)
        self.assertFalse(r["ok"])
        self.assertIn("already installed", r["detail"])
        self.assertEqual(config.load()["role"], "orchestrator")
        shutil.rmtree(self.tmp)
        os.makedirs(self.tmp)
        self.assertTrue(hostsetup.cooling_host(self.CODE)["ok"])
        self.assertTrue(hostsetup.cooling_host(self.CODE)["ok"])            # running it again is fine (repair or new code)

    def test_a_bad_code_or_a_non_root_user_stops_it(self):
        self.assertFalse(hostsetup.cooling_host("DLLM1-garbage")["ok"])
        with mock.patch.object(hostsetup.os, "geteuid", return_value=1000, create=True):
            r = hostsetup.cooling_host(self.CODE)
        self.assertEqual((r["ok"], "root" in r["detail"]), (False, True))


class Supported(unittest.TestCase):
    def test_the_card_is_only_offered_where_it_can_work(self):
        with mock.patch.object(hostsetup.os, "name", "posix"), mock.patch.object(hostsetup.shutil, "which", return_value="/usr/bin/ssh"):
            self.assertTrue(hostsetup.supported("x.pyz"))
            with mock.patch("dllm.selfupdate.current_pyz", return_value=None):
                self.assertFalse(hostsetup.supported())
        with mock.patch.object(hostsetup.os, "name", "nt"):
            self.assertFalse(hostsetup.supported("x.pyz"))
        with mock.patch.object(hostsetup.os, "name", "posix"), mock.patch.object(hostsetup.shutil, "which", return_value=None):
            self.assertFalse(hostsetup.supported("x.pyz"))


class Session(unittest.TestCase):
    def test_the_askpass_script_never_holds_the_password_and_the_child_gets_it_in_its_environment(self):
        seen = {}

        def run(argv, input=None, capture_output=None, env=None, timeout=None, start_new_session=None):
            with open(env["SSH_ASKPASS"]) as f:
                seen.update(argv=argv, env=env, script=f.read(), mode=os.stat(env["SSH_ASKPASS"]).st_mode & 0o777, new=start_new_session)
            return NS(returncode=0, stdout=b"ok", stderr=b"")
        s = hostsetup.Ssh("192.0.2.250", "root", PW, run=run)
        d = s.dir
        try:
            self.assertEqual(s("echo hi")[0], 0)
        finally:
            s.close()
        self.assertNotIn(PW, seen["script"])
        self.assertEqual(seen["env"]["DLLM_SSH_PW"], PW)
        self.assertEqual((seen["env"]["SSH_ASKPASS_REQUIRE"], seen["mode"], seen["new"]), ("force", 0o700, True))
        self.assertNotIn(PW, " ".join(seen["argv"]))                      # not on the command line
        self.assertIn("StrictHostKeyChecking=accept-new", seen["argv"])
        self.assertIn("root@192.0.2.250", seen["argv"])
        self.assertFalse(os.path.exists(d))                                # the script is deleted

    def test_the_password_is_scrubbed_from_whatever_ssh_says(self):
        run = lambda *a, **k: NS(returncode=255, stdout=b"", stderr=f"Permission denied ({PW})".encode())
        s = hostsetup.Ssh("192.0.2.250", "root", PW, run=run)
        try:
            rc, out = s("x")
        finally:
            s.close()
        self.assertEqual(rc, 255)
        self.assertNotIn(PW, out)


class FakeSsh:
    """Plays the host: answers the probe, accepts the copy and the install, and remembers what it was sent."""
    log = []
    probe = {"uid": "0", "os": "Linux", "py": "1", "sd": "1", "sudo": "1", "nopass": "0"}
    install = (0, '{"ok": true, "detail": "installed as a system service (runs as root)"}')
    auth_ok = True

    def __init__(self, ip, user, pw):
        self.ip, self.user, self.pw = ip, user, pw

    def __call__(self, remote, stdin=b"", timeout=0):
        FakeSsh.log.append((remote, stdin))
        if remote == hostsetup.PROBE:
            return (0, "".join(f"{k}={v}\n" for k, v in self.probe.items())) if self.auth_ok else (255, f"Permission denied for {self.user}")
        if "cooling-host" in remote:
            return self.install
        return 0, ""

    def close(self):
        pass

    def _clean(self, t):
        return t.replace(PW, "***")


class Cl:
    def __init__(self, join=True):
        self.events = []
        nodes = [NS(id="h:8765", host="192.0.2.250", name="host-a")] if join else []
        self.reg = NS(all=lambda: nodes, is_up=lambda n: True)

    def join_code(self):
        return "DLLM1-THECODE"

    def event(self, msg, **kw):
        self.events.append(msg)


class Install(unittest.TestCase):
    def setUp(self):
        FakeSsh.log = []
        FakeSsh.probe = dict(FakeSsh.probe, uid="0", os="Linux", py="1", sd="1", sudo="1", nopass="0")
        FakeSsh.install = (0, '{"ok": true, "detail": "installed as a system service (runs as root)"}')
        FakeSsh.auth_ok = True
        self.pyz = Path(tempfile.mkdtemp()) / "dllm.pyz"
        self.pyz.write_bytes(b"PYZ-BYTES")
        self.addCleanup(lambda: shutil.rmtree(self.pyz.parent, ignore_errors=True))
        with hostsetup._LOCK:
            hostsetup._JOB.update(running=False, steps=[], error=None, ok=None)

    def go(self, cl=None, user="root", wait=1, **kw):
        cl = cl or Cl()
        with mock.patch.object(hostsetup.shutil, "which", return_value="/usr/bin/ssh"), mock.patch.object(hostsetup.os, "name", "posix"):
            r = hostsetup.start(cl, "192.0.2.250", user, PW, kw.pop("name", None), pyz=self.pyz, wait=wait, ssh_cls=FakeSsh)
            for _ in range(200):
                if not hostsetup.status()["running"]:
                    break
                time.sleep(0.02)
        return r, hostsetup.status(), cl

    def test_root_end_to_end_the_code_goes_through_stdin_and_the_pyz_is_copied(self):
        r, st, cl = self.go(name="host-a")
        self.assertEqual(r[0], 202)
        self.assertTrue(st["ok"], st)
        copy = next(x for x in FakeSsh.log if ".dllm-cooling.pyz" in x[0] and x[1] == b"PYZ-BYTES")
        self.assertIn("cat >", copy[0])
        run = next(x for x in FakeSsh.log if "cooling-host" in x[0])
        self.assertNotIn("sudo", run[0])
        self.assertIn("--join-stdin", run[0])
        self.assertIn("--name host-a", run[0])
        self.assertEqual(run[1], b"DLLM1-THECODE\n")                       # no password line for root
        self.assertNotIn("THECODE", run[0])                                # the code is never on a command line
        self.assertTrue(any(x[0].startswith("rm -f") for x in FakeSsh.log))
        self.assertTrue(any("joined in cooling-only mode" in e for e in cl.events))

    def test_a_user_with_sudo_gives_the_password_to_sudo_first_and_never_on_the_command_line(self):
        FakeSsh.probe.update(uid="1000")
        r, st, _ = self.go(user="david")
        self.assertTrue(st["ok"], st)
        run = next(x for x in FakeSsh.log if "cooling-host" in x[0])
        self.assertTrue(run[0].startswith("sudo -S -p"))
        self.assertEqual(run[1], PW.encode() + b"\nDLLM1-THECODE\n")
        self.assertNotIn(PW, " ".join(x[0] for x in FakeSsh.log))

    def test_passwordless_sudo_does_not_get_a_password_line(self):
        FakeSsh.probe.update(uid="1000", nopass="1")
        _, st, _ = self.go(user="david")
        self.assertEqual(next(x for x in FakeSsh.log if "cooling-host" in x[0])[1], b"DLLM1-THECODE\n")

    def test_the_password_is_nowhere_in_the_state_the_events_or_the_errors(self):
        FakeSsh.auth_ok = False
        _, st, cl = self.go()
        self.assertFalse(st["ok"])
        self.assertNotIn(PW, json.dumps(st) + " ".join(cl.events))
        FakeSsh.auth_ok = True
        _, st, cl = self.go()
        self.assertNotIn(PW, json.dumps(st) + " ".join(cl.events))

    def test_each_problem_says_what_to_do(self):
        for patch, text in (({"os": "FreeBSD"}, "Linux"), ({"py": "0"}, "Python 3.9"), ({"sd": "0"}, "systemd"), ({"uid": "1000", "sudo": "0"}, "sudo")):
            FakeSsh.probe = dict(FakeSsh.probe, uid="0", os="Linux", py="1", sd="1", sudo="1", nopass="0")
            FakeSsh.probe.update(patch)
            _, st, _ = self.go(user="david")
            self.assertFalse(st["ok"], patch)
            self.assertIn(text, st["error"])
        FakeSsh.probe = dict(FakeSsh.probe, uid="0", os="Linux", py="1", sd="1", sudo="1", nopass="0")
        FakeSsh.auth_ok = False
        self.assertIn("could not sign in", self.go()[1]["error"])
        FakeSsh.auth_ok = True
        FakeSsh.install = (1, '{"ok": false, "detail": "DLLM is already installed here (role orchestrator)"}')
        self.assertIn("already installed", self.go()[1]["error"])

    def test_a_host_that_never_shows_up_is_reported(self):
        _, st, _ = self.go(cl=Cl(join=False), wait=0.1)
        self.assertFalse(st["ok"])
        self.assertIn("did not appear", st["error"])

    def test_it_refuses_before_connecting_when_it_cannot_work(self):
        cl = Cl()
        self.assertEqual(hostsetup.start(cl, "nope", "root", PW)[0], 400)
        self.assertEqual(hostsetup.start(cl, "192.0.2.250", "root", "")[0], 400)
        with mock.patch.object(hostsetup.shutil, "which", return_value=None):
            self.assertEqual(hostsetup.start(cl, "192.0.2.250", "root", PW, pyz=self.pyz)[0], 409)
        with mock.patch.object(hostsetup.shutil, "which", return_value="/usr/bin/ssh"), mock.patch("dllm.selfupdate.current_pyz", return_value=None):
            self.assertEqual(hostsetup.start(cl, "192.0.2.250", "root", PW)[0], 409)
        self.assertEqual(FakeSsh.log, [])

    def test_only_one_installation_at_a_time(self):
        with hostsetup._LOCK:
            hostsetup._JOB["running"] = True
        with mock.patch.object(hostsetup.shutil, "which", return_value="/usr/bin/ssh"), mock.patch.object(hostsetup.os, "name", "posix"):
            self.assertEqual(hostsetup.start(Cl(), "192.0.2.250", "root", PW, pyz=self.pyz)[0], 409)


if __name__ == "__main__":
    unittest.main()
