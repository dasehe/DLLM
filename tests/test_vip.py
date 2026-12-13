# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""0.49.x: IP flotante del clúster (validación, designación, ayudante de Linux, y quién la tiene según el rol)."""
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import config, ha, ha_admin, vip  # noqa: E402
from dllm.orch_base import Registry  # noqa: E402

HELPER = Path(__file__).resolve().parent.parent / "dllm" / "vip_helper.sh"
SECRET = "secreto-de-prueba-123456789012345"


class Validacion(unittest.TestCase):
    def test_la_ip_debe_ser_de_la_misma_red_y_no_estar_reservada(self):
        self.assertEqual(vip.validate("192.168.1.200", "192.168.1.10", 24), "192.168.1.200")
        for mala, msg in (("hola", "IPv4"), ("192.168.2.5", "misma red"), ("192.168.1.0", "difusión"), ("192.168.1.255", "difusión")):
            with self.assertRaises(ValueError) as e:
                vip.validate(mala, "192.168.1.10", 24)
            self.assertIn(msg, str(e.exception))
        with self.assertRaises(ValueError):
            vip.validate("192.168.1.20", "192.168.1.10", 24, taken={"192.168.1.20"})              # ya la usa un orquestador o un nodo

    def test_designa_la_primera_libre_empezando_por_el_final(self):
        usados = {"192.168.1.254", "192.168.1.253"}
        with mock.patch.object(vip, "in_use", side_effect=lambda ip, timeout=1.0: ip in usados):
            self.assertEqual(vip.suggest("192.168.1.10", 24), "192.168.1.252")
        with mock.patch.object(vip, "in_use", return_value=True):
            self.assertIsNone(vip.suggest("192.168.1.10", 24))                                    # sin hueco libre
        with mock.patch.object(vip, "in_use", return_value=False):
            self.assertEqual(vip.suggest("192.168.1.10", 24, taken={"192.168.1.254"}), "192.168.1.253")


class Simulado(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {"DLLM_VIP_DRYRUN": "1"})
        e.start()
        self.addCleanup(e.stop)

    def test_poner_y_quitar_sin_tocar_la_red(self):
        self.assertFalse(vip.present("192.168.1.200"))
        self.assertEqual(vip.up("192.168.1.200", 24, "eth0")[0], True)
        self.assertTrue(vip.present("192.168.1.200"))
        self.assertTrue(vip.down("192.168.1.200")[0])
        self.assertFalse(vip.present("192.168.1.200"))


class Rol(unittest.TestCase):
    """El activo la tiene; si se aparta, queda ciego o se detiene, la suelta; una reserva no la tiene."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {"DLLM_VIP_DRYRUN": "1"})
        e.start()
        self.addCleanup(e.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://192.168.1.10:8080"))
        c["vip"] = {"ip": "192.168.1.200", "off": False}
        c["peers"] = [{"id": "b", "name": "B", "url": "http://192.168.1.11:8080", "host": "192.168.1.11", "port": 8080, "beacon_port": 50999, "priority": 2}]
        ha.save_conf(c)
        self.act = ha.HAActive(types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [], event=lambda *a, **k: None), Registry(SECRET), SECRET)
        self.act.c = c

    def test_el_activo_la_pone_y_la_suelta_al_apartarse(self):
        self.act.ensure_vip()
        self.assertTrue(vip.present("192.168.1.200"))
        self.assertTrue(self.act.vip_state["present"])
        self.act.stopping = True                                                     # relevo planificado, parada o vallado
        self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))

    def test_si_esta_ciego_no_la_tiene(self):
        self.act.ensure_vip()
        self.act.blind_ticks = 2                                                     # no alcanza ningún nodo de fuera del clúster
        self.assertTrue(self.act.degraded())
        self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))
        self.assertTrue(self.act.status()["degraded"])

    def test_en_mantenimiento_no_la_tiene(self):
        self.act.c["maintenance"] = True
        self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))

    def test_si_otra_maquina_responde_espera_y_no_la_pisa(self):
        with mock.patch.object(vip, "in_use", return_value=True):
            self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))
        self.assertTrue(self.act.vip_state["waiting"])
        self.act.ensure_vip()                                                        # ya la soltó
        self.assertTrue(vip.present("192.168.1.200"))

    def test_cambiar_la_ip_a_mano_automatica_o_quitarla(self):
        self.act.ensure_vip()
        new = self.act.set_vip("192.168.1.201")
        self.assertEqual(new["ip"], "192.168.1.201")
        self.assertFalse(vip.present("192.168.1.200"))                               # la vieja se suelta
        self.assertTrue(vip.present("192.168.1.201"))
        self.assertGreater(ha.conf()["gen"], 0)                                      # y todos los miembros la conocerán (lista versionada)
        self.assertEqual(ha.conf()["vip"]["ip"], "192.168.1.201")
        with self.assertRaises(ValueError):
            self.act.set_vip("192.168.1.11")                                        # es la de otro orquestador
        with self.assertRaises(ValueError):
            self.act.set_vip("10.9.9.9")                                            # otra red
        self.assertEqual(self.act.set_vip("off")["off"], True)
        self.assertFalse(vip.present("192.168.1.201"))
        with mock.patch.object(vip, "suggest", return_value="192.168.1.250"):
            self.assertEqual(self.act.set_vip("auto")["ip"], "192.168.1.250")

    def test_las_reservas_conocen_la_ip_y_no_la_tienen(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://192.168.1.11:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://192.168.1.10:8080", "host": "192.168.1.10", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        st.merge_group([c["peers"][0], ha.member(c)], gen=3, vip={"ip": "192.168.1.200", "off": False})
        self.assertEqual(ha.conf()["vip"]["ip"], "192.168.1.200")                  # la conocen todos
        vip.up("192.168.1.200")                                                      # (quedó puesta de un activo anterior)
        st.drop_stale_vip(time.time())
        self.assertFalse(vip.present("192.168.1.200"))

    def test_al_crear_el_cluster_se_designa_una_si_no_se_dice_otra(self):
        ha.save_conf(dict(ha.DEFAULTS))
        with mock.patch.object(vip, "suggest", return_value="192.168.1.250"):
            c = ha_admin.create("Casa", "A", "http://192.168.1.10:8080")
        self.assertEqual(c["vip"]["ip"], "192.168.1.250")
        ha.save_conf(dict(ha.DEFAULTS))
        with mock.patch.object(vip, "network_of", return_value=__import__("ipaddress").ip_network("192.168.1.0/24")):
            c = ha_admin.create("Casa", "A", "http://192.168.1.10:8080", vip_ip="192.168.1.205")
        self.assertEqual(c["vip"]["ip"], "192.168.1.205")                          # la que pide el usuario
        ha.save_conf(dict(ha.DEFAULTS))
        with mock.patch.object(vip, "network_of", return_value=__import__("ipaddress").ip_network("192.168.1.0/24")):
            with self.assertRaises(ValueError):
                ha_admin.create("Casa", "A", "http://192.168.1.10:8080", vip_ip="172.16.0.5")


@unittest.skipIf(os.name == "nt", "ayudante de Linux")
class Ayudante(unittest.TestCase):
    """El ayudante (que correrá como root) rechaza lo que no sea una IPv4 razonable y una interfaz real, sin llegar a tocar la red."""

    def run_helper(self, *args):
        r = subprocess.run(["sh", str(HELPER)] + list(args), capture_output=True, text=True)
        return r.returncode, r.stderr

    def test_rechaza_argumentos_malos(self):
        for args in ((), ("add", "1.2.3.4/24"), ("add", "999.1.1.1/24", "lo"), ("add", "127.0.0.1/8", "lo"), ("add", "224.0.0.1/24", "lo"),
                     ("add", "192.168.1.200/99", "lo"), ("add", "192.168.1.200/24", "../etc"), ("add", "192.168.1.200/24", "no-existe0"),
                     ("add", "192.168.1.200; rm -rf /", "lo"), ("add", "192.168.1.200/24", "lo", "1"), ("add", "192.168.1.200/24", "lo", "999"), ("add", "192.168.1.200/24", "lo", "x"), ("borrar", "192.168.1.200/24", "lo"), ("add", "192.168.1.200", "lo")):
            code, err = self.run_helper(*args)
            self.assertEqual(code, 2, (args, err))

    def test_la_caducidad_llega_al_ayudante_como_ultimo_argumento(self):
        with mock.patch.object(vip.os, "geteuid", return_value=1000), mock.patch.object(vip, "helper_installed", return_value=True), \
                mock.patch.object(vip, "_run", return_value=(0, "")) as run, mock.patch.object(vip, "_osn", return_value="linux"), \
                mock.patch.object(vip, "dry", return_value=False):
            vip.up("192.168.1.200", 24, "eth0", ttl=12)
        self.assertEqual(run.call_args[0][0], ["sudo", "-n", vip.HELPER, "add", "192.168.1.200/24", "eth0", "12"])

    def test_el_prefijo_se_extrae_bien_de_la_salida_de_ip(self):
        """Regresión: un sed voraz devolvía «2:24» al quitar la IP (visto en una VM real)."""
        src = HELPER.read_text()
        awk = src[src.index("awk -v ip=\"$ip\" '") + len("awk -v ip=\"$ip\" '"):]
        awk = awk[:awk.index("'")]
        out = ("2: ens18    inet 192.168.1.250/24 brd 192.168.1.255 scope global secondary ens18:dllm\\       valid_lft 9sec preferred_lft 9sec\n"
               "2: ens18    inet 192.168.1.152/16 brd 192.168.1.255 scope global ens18\\       valid_lft forever preferred_lft forever\n")
        for ip, pre in (("192.168.1.250", "24"), ("192.168.1.152", "16"), ("192.168.1.9", "")):
            r = subprocess.run(["awk", "-v", f"ip={ip}", awk], input=out, capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), pre)

    def test_sintaxis_del_script(self):
        self.assertEqual(subprocess.run(["sh", "-n", str(HELPER)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
