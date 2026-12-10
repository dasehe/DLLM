# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Que el equipo no deje caer el nodo (0.49.0): sin suspensión y sin ahorro de energía en la red/USB, reversible."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import power  # noqa: E402

PCFG_USB = "Índice de configuración de CA actual: 0x00000001\\nÍndice de configuración de CC actual: 0x00000001"
PCFG_SLEEP = ("Mínimo de configuración posible: 0x00000000\\nMáximo de configuración posible: 0xffffffff\\n"
              "Incremento de configuración posible: 0x00000001\\nÍndice de configuración de CA actual: 0x00000708\\n"
              "Índice de configuración de CC actual: 0x00000384").replace("\\n", "\n")


class Windows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def runner(self, admin=True):
        def run(cmd, timeout=90):
            self.calls.append(cmd)
            if cmd[0] == "powershell" and "Get-NetAdapter" in cmd[-1]:
                if not admin:
                    return 0, json.dumps({"admin": False, "adapters": [], "adv": [], "skipped": []})
                return 0, "ruido " + json.dumps({"admin": True, "adapters": [{"name": "Ethernet 2", "selective": "Enabled"}],
                                                 "adv": [{"name": "Ethernet 2", "prop": "Green Ethernet", "value": "Enabled"}],
                                                 "wmi": [{"inst": "USB\\ROOT_HUB30\\4&1&0&0"}, {"inst": "PCI\\VEN_8086&DEV_51ED\\3&0&A0"}],
                                                 "skipped": []})
            if cmd[:2] == ["powercfg", "/q"]:
                return 0, (PCFG_USB if cmd[3] == power.USB_SUB else PCFG_SLEEP.replace("\n", "\n"))
            return 0, ""
        return run

    def test_aplica_y_deshace_lo_que_habia(self):
        p = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        st = p.apply()
        self.assertTrue(st["enabled"])
        txt = " | ".join(st["items"])
        for frag in ("sin suspensión del sistema", "Ethernet 2: sin suspensión selectiva", "«Green Ethernet» desactivado",
                     "desactivado en 2 dispositivo(s)",
                     "suspensión selectiva de USB con corriente", "suspender el equipo con corriente"):
            self.assertIn(frag, txt)
        self.assertNotIn("suspender el equipo con batería", txt)           # con batería no se toca el reposo
        sets = [c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")]
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.USB_SUB, power.USB_SELECTIVE, "0"], sets)
        self.assertIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.USB_SUB, power.USB_SELECTIVE, "0"], sets)
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.SLEEP_SUB, power.STANDBY_IDLE, "0"], sets)
        self.assertNotIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.SLEEP_SUB, power.STANDBY_IDLE, "0"], sets)
        bk = json.loads(Path(self.tmp, "power_backup.json").read_text())["windows"]
        self.assertEqual(bk["powercfg"], {"usb": [1, 1], "standby": [0x708, 0x384], "display": [0x708, 0x384],
                                       "lockdisplay": [0x708, 0x384], "lid": [0x708, 0x384]})
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.VIDEO_SUB, power.VIDEO_IDLE, "0"], sets)
        self.assertNotIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.VIDEO_SUB, power.VIDEO_IDLE, "0"], sets)
        self.assertIn("apagar la pantalla", txt)
        self.assertIn("con la sesión bloqueada", txt)
        self.assertIn("al cerrar la tapa con corriente", txt)
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.BUTTONS_SUB, power.LID_ACTION, "0"], sets)
        self.assertNotIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.BUTTONS_SUB, power.LID_ACTION, "0"], sets)
        self.assertIn(["powercfg", "/attributes", power.VIDEO_SUB, power.CONSOLE_LOCK, "-ATTRIB_HIDE"], self.calls)
        self.calls.clear()
        p.revert()
        back = [c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")]
        self.assertIn(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", power.SLEEP_SUB, power.STANDBY_IDLE, str(0x708)], back)
        self.assertIn(["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", power.USB_SUB, power.USB_SELECTIVE, "1"], back)
        ps = [c for c in self.calls if c[0] == "powershell"][0][-1]
        self.assertIn("Ethernet 2", ps)
        self.assertIn("Green Ethernet", ps)
        self.assertIn("ROOT_HUB30", ps)              # el concentrador y el controlador USB vuelven a poder apagarse
        self.assertIn("MSPower_DeviceEnable", ps)
        self.assertFalse(p.status()["enabled"])
        self.assertFalse(Path(self.tmp, "power_backup.json").exists())     # nada pendiente de deshacer

    def test_sin_administrador_solo_impide_la_suspension_y_lo_dice(self):
        p = power.Power(home=self.tmp, run=self.runner(admin=False), system="windows", admin=False)
        st = p.apply()
        self.assertEqual(len(st["items"]), 1)
        self.assertIn("administrador", " ".join(st["skipped"]))
        self.assertIn("dllm power on", " ".join(st["skipped"]))
        self.assertEqual([c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")], [])
        p.revert()

    def test_el_agente_sin_administrador_respeta_lo_aplicado_al_instalar(self):
        """El agente no corre como administrador: lo que aplicó el instalador (o `dllm power on`) no se pierde ni se repite, y
        deshacerlo desde el orquestador sin permisos lo dice y conserva la copia."""
        adm = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        adm.apply()
        adm._release_awake()
        self.calls.clear()
        ag = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=False)
        st = ag.apply()
        self.assertIn("ya desactivado", " ".join(st["items"]))
        self.assertEqual([c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")], [])
        st = ag.revert()
        self.assertIn("administrador", " ".join(st["skipped"]))
        self.assertTrue(Path(self.tmp, "power_backup.json").exists())       # sigue pudiendo deshacerse luego
        self.assertEqual([c for c in self.calls if c[0] == "powercfg" and c[1].startswith("/set")], [])
        adm2 = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        adm2.revert()
        self.assertFalse(Path(self.tmp, "power_backup.json").exists())

    def test_un_ajuste_nuevo_se_aplica_sobre_una_copia_antigua(self):
        """Una copia hecha por una versión anterior (sin «display») no se pierde: se añade lo que falta sin tocar lo ya guardado."""
        old = {"windows": {"adapters": [], "adv": [], "wmi": [], "powercfg": {"usb": [1, 1], "standby": [0x708, 0x384]}}}
        Path(self.tmp, "power_backup.json").write_text(json.dumps(old))
        p = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        st = p.apply()
        self.assertIn("apagar la pantalla", " ".join(st["items"]))
        bk = json.loads(Path(self.tmp, "power_backup.json").read_text())["windows"]
        self.assertEqual(bk["powercfg"]["usb"], [1, 1])             # lo original no se sobrescribe con lo ya modificado
        self.assertIn("display", bk["powercfg"])
        p.revert()

    def test_cli_power(self):
        code, lines = power.cli("status")
        self.assertEqual(code, 0)
        self.assertTrue(any("Permisos" in l for l in lines))

    def test_aplicar_dos_veces_no_duplica(self):
        p = power.Power(home=self.tmp, run=self.runner(), system="windows", admin=True)
        p.apply()
        n = len(self.calls)
        p.apply()
        self.assertEqual(len(self.calls), n)
        p.revert()


@unittest.skipIf(os.name == "nt", "simula /sys de Linux: sus nombres (1-2:1.0) y enlaces simbólicos no existen en Windows")
class Linux(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.net = os.path.join(self.tmp, "net")
        usbdev = Path(self.tmp, "devices", "pci0", "usb1", "1-2")
        (usbdev / "power").mkdir(parents=True)
        (usbdev / "power" / "control").write_text("auto\n")
        (usbdev / "1-2:1.0").mkdir()
        Path(self.net, "enx1", ).mkdir(parents=True)
        os.symlink(usbdev / "1-2:1.0", os.path.join(self.net, "enx1", "device"))
        Path(self.net, "lo").mkdir()
        pci = Path(self.tmp, "devices", "pci0", "eth0dev")
        pci.mkdir(parents=True)
        Path(self.net, "eth0").mkdir()
        os.symlink(pci, os.path.join(self.net, "eth0", "device"))
        self.ctl = usbdev / "power" / "control"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_usb_siempre_encendido_y_se_deshace(self):
        p = power.Power(home=self.tmp, run=lambda *a, **k: (1, ""), system="linux", sysfs=self.net)
        st = p.apply()
        self.assertEqual(self.ctl.read_text().strip(), "on")
        self.assertIn("adaptador USB enx1: siempre encendido", st["items"])
        self.assertFalse(any("eth0" in i for i in st["items"]))             # el PCI no se toca
        p.revert()
        self.assertEqual(self.ctl.read_text().strip(), "auto")
        self.assertFalse(Path(self.tmp, "power_backup.json").exists())

    def test_sin_permisos_se_anota_y_no_falla(self):
        os.chmod(self.ctl, 0o444)
        try:
            p = power.Power(home=self.tmp, run=lambda *a, **k: (1, ""), system="linux", sysfs=self.net)
            if os.geteuid() == 0:
                self.skipTest("root puede escribir igualmente")
            st = p.apply()
            self.assertTrue(any("requiere root" in s for s in st["skipped"]))
        finally:
            os.chmod(self.ctl, 0o644)
            p.revert()


class Opciones(unittest.TestCase):
    def test_el_instalador_lo_recuerda_en_la_configuracion_del_agente(self):
        from dllm import config
        cfg = config.default("node")
        cfg.update(secret="s" * 20, bin_dir="/x")
        self.assertNotIn("--no-power-tweaks", config.agent_argv(cfg))          # por defecto activado
        cfg["agent"]["power_tweaks"] = False
        self.assertIn("--no-power-tweaks", config.agent_argv(cfg))

    def test_un_secreto_que_empieza_por_guion_no_rompe_el_arranque(self):
        """Antes `--secret -abc…` (1 de cada 64 secretos generados) lo tomaba argparse por otra opción y el agente no arrancaba."""
        from dllm import cli, config
        for sec in ("-" + "x" * 42, "_" + "y" * 42, "abc" + "z" * 40):
            cfg = config.default("both")
            cfg.update(secret=sec, bin_dir="/x", models_dir="/m")
            p = cli.build_parser()
            self.assertEqual(p.parse_args(config.agent_argv(cfg)).secret, sec)
            self.assertEqual(p.parse_args(config.up_argv(cfg)).secret, sec)

    def test_el_asistente_lo_activa_por_defecto_y_se_puede_apagar(self):
        from dllm import wizard
        base = {"role": "node", "name": "n1", "install_dir": tempfile.mkdtemp()}
        try:
            self.assertTrue(wizard.Setup(emit=lambda *a, **k: None, dry_run=True).normalize(dict(base))["power_tweaks"])
            self.assertFalse(wizard.Setup(emit=lambda *a, **k: None, dry_run=True).normalize(dict(base, power_tweaks=False))["power_tweaks"])
        finally:
            shutil.rmtree(base["install_dir"], ignore_errors=True)




try:
    from test_restore import Cluster, slow  # noqa: E402
except ImportError:   # al ejecutarse suelto desde otra carpeta
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_restore import Cluster, slow  # noqa: E402


@slow
@unittest.skipIf(os.name == "nt", "usa grupos de procesos POSIX y mocks con shebang")
class DesdeElOrquestador(Cluster):
    def test_el_orquestador_activa_y_desactiva_los_ajustes_de_energia(self):
        st, d = self.api("GET", "/api/state")
        n = d["nodes"][0]
        self.assertIn("power", n)                                   # el agente informa de lo aplicado
        self.assertTrue(n["power"]["wanted"])
        st, r = self.api("POST", "/api/node/settings", {"node": n["id"], "power_tweaks": False})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.api("GET", "/api/state")[1]["nodes"][0]["power"]["wanted"] is False, 20, "ajuste apagado")
        self.assertFalse(self.api("GET", "/api/state")[1]["nodes"][0]["power"]["enabled"])
        self.assertEqual(self.api("GET", "/api/state")[1]["nodes"][0]["settings"].get("power_tweaks"), False)
        st, r = self.api("POST", "/api/node/settings", {"node": n["id"], "power_tweaks": True})
        self.assertEqual(st, 200, r)
        self.wait(lambda: self.api("GET", "/api/state")[1]["nodes"][0]["power"]["wanted"] is True, 20, "ajuste encendido")
        self.assertNotIn("power_tweaks", self.api("GET", "/api/state")[1]["nodes"][0]["settings"])
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": n["id"], "power_tweaks": "sí"})[0], 400)


if __name__ == "__main__":
    unittest.main()
