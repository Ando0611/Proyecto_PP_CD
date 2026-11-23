"""
Prueba automática (sin GUI) de los mecanismos del tercer parcial.

Levanta 4 nodos en malla y 4 células servidor SIN genes, y usa sockets
crudos para simular una GUI y el Gestor de Servicios. Verifica:

  - alta de microservicios desde el gestor (carga dinámica)
  - foliado: folio, huella, ACK, Min. # de ACK, EVT_CONF, respuesta
  - que una segunda GUI no recibe respuestas ajenas
  - rechazo cuando no se alcanza el Min. # de ACK
  - modificación (SUM v1 -> v2) y baja de un servicio
  - falla de una célula, clonación automática y detención de la clonación

Uso:
    python3 tests/test_tercer_parcial.py
"""

import os
import queue
import signal
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from common.protocol import enviar, make_conexion, make_solicitud, mensaje, recibir  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = 6101
procs = []


def lanzar(*args):
    p = subprocess.Popen([sys.executable, *args], cwd=ROOT, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    procs.append(p)
    return p


class Cliente:
    """Célula simulada: guarda todos los mensajes que recibe."""

    def __init__(self, entidad, cid, puerto):
        self.id = cid
        self.sock = socket.create_connection(("127.0.0.1", puerto))
        enviar(self.sock, make_conexion(entidad, cid))
        self.q = queue.Queue()
        self.celulas = {}  # latidos: id -> mensaje HB
        threading.Thread(target=self._leer, daemon=True).start()

    def _leer(self):
        for m in recibir(self.sock):
            if m.get("codigo") == "HB":
                self.celulas[m["origen"]] = (m, time.time())
            else:
                self.q.put(m)

    def esperar(self, pred, timeout=5.0):
        fin = time.time() + timeout
        while time.time() < fin:
            try:
                m = self.q.get(timeout=fin - time.time())
            except queue.Empty:
                break
            if pred(m):
                return m
        return None

    def vivas(self, servicio=None):
        ahora = time.time()
        return sorted(c for c, (m, t) in self.celulas.items()
                      if ahora - t < 2.5 and (servicio is None or servicio in m["genes"]))

    def operar(self, folio, op, a, b, min_ack):
        """Ejecuta el protocolo de foliado como lo hace la GUI."""
        req = make_solicitud(self.id, folio, op, a, b)
        enviar(self.sock, req)
        acks, fin = [], time.time() + 1.0
        while time.time() < fin:
            m = self.esperar(lambda m: m.get("codigo") == "ACK" and m.get("folio") == folio, fin - time.time())
            if m:
                acks.append(m)
        if len(acks) < min_ack:
            return acks, None
        enviar(self.sock, mensaje("EVT_CONF", self.id, folio=folio, destino=acks[0]["origen"], intento=1))
        res = self.esperar(lambda m: m.get("codigo", "").endswith("_RES") and m.get("folio") == folio)
        enviar(self.sock, mensaje("EVT_FIN", self.id, folio=folio))
        return acks, res


def check(cond, texto):
    print(("  OK   " if cond else "  FALLA") + " " + texto)
    if not cond:
        raise SystemExit(1)


def main():
    for i in range(4):
        vecinos = [f"127.0.0.1:{BASE + j}" for j in range(i)]
        lanzar("node/node.py", "--id", f"N{i + 1}", "--port", str(BASE + i),
               *(["--vecinos", *vecinos] if vecinos else []))
        time.sleep(0.4)
    for i in range(4):
        lanzar("server/server.py", "--nodo", f"127.0.0.1:{BASE + i}")
    gui = Cliente("gui", "GUI-test", BASE)
    otra = Cliente("gui", "GUI-otra", BASE + 3)
    gestor = Cliente("gestor", "GESTOR-test", BASE + 2)
    time.sleep(2.5)

    print("== Arranque sin genes ==")
    celulas = gestor.vivas()
    check(len(celulas) == 4, f"4 células vivas: {celulas}")
    check(all(not gestor.celulas[c][0]["genes"] for c in celulas), "ninguna tiene genes activos")
    acks, res = gui.operar("GUI-test-0001", "+", 1, 2, 2)
    check(len(acks) == 0 and res is None, "sin genes nadie da ACK y el evento se rechaza")

    print("== Alta desde el gestor ==")
    for c in celulas[:3]:
        enviar(gestor.sock, mensaje("SVC_ALTA", gestor.id, destino=c, archivo="SUM_v1.py"))
        r = gestor.esperar(lambda m: m.get("codigo") == "SVC_RES" and m["origen"] == c)
        check(r and r["ok"], f"alta SUM_v1.py en {c}: {r and r['detalle']}")
    enviar(gestor.sock, mensaje("SVC_ALTA", gestor.id, destino=celulas[3], archivo="DIV_v1.py"))
    gestor.esperar(lambda m: m.get("codigo") == "SVC_RES")
    time.sleep(1.5)

    print("== Foliado ==")
    acks, res = gui.operar("GUI-test-0002", "+", 5, 3, 2)
    check(len(acks) == 3, f"3 ACK para SUM_REQ (huella de un ACK: {acks and acks[0]['huella']})")
    check(res and res["resultado"] == 8 and res["folio"] == "GUI-test-0002",
          f"respuesta con folio correcto: {res and res['resultado']} por {res and res['origen']}")
    check(res["huella"][0] == "GUI-test" and res["origen"] in res["huella"], f"huella {res['huella']}")
    ajeno = otra.esperar(lambda m: m.get("destino") == "GUI-test", 0.5)
    check(ajeno is not None, "la otra GUI ve el broadcast ajeno (llega por la red)...")
    check(ajeno.get("folio", "").startswith("GUI-test"), "...pero su folio no es suyo, así que lo ignora")
    acks, res = gui.operar("GUI-test-0003", "/", 9, 3, 2)
    check(len(acks) == 1 and res is None, "DIV con 1 ACK y Min. # de ACK 2 -> rechazado")
    acks, res = gui.operar("GUI-test-0004", "/", 9, 3, 1)
    check(res and res["resultado"] == 3, "DIV con Min. # de ACK 1 -> 3.0")

    print("== Modificación y baja ==")
    enviar(gestor.sock, mensaje("SVC_MOD", gestor.id, destino=celulas[0], archivo="SUM_v2.py"))
    r = gestor.esperar(lambda m: m.get("codigo") == "SVC_RES")
    check(r and r["ok"], f"modificación: {r and r['detalle']}")
    enviar(gestor.sock, mensaje("SVC_BAJA", gestor.id, destino=celulas[1], servicio="SUM"))
    r = gestor.esperar(lambda m: m.get("codigo") == "SVC_RES")
    check(r and r["ok"], f"baja: {r and r['detalle']}")
    acks, res = gui.operar("GUI-test-0005", "+", 2, 2, 2)
    check(sorted(a["origen"] for a in acks) == sorted([celulas[0], celulas[2]]),
          "tras la baja esa célula ya no da ACK")
    check(any("v2.0" in a["gen"] for a in acks), f"una célula usa la versión 2: {[a['gen'] for a in acks]}")

    print("== Falla y autorrecuperación ==")
    time.sleep(1.5)
    victima = celulas[2]
    pid = gestor.celulas[victima][0]["pid"]
    os.kill(pid, signal.SIGKILL)
    print(f"  se mata {victima} (pid {pid})")
    clon = None
    fin = time.time() + 12
    while time.time() < fin and not clon:
        time.sleep(0.5)
        for c, (m, _) in list(gestor.celulas.items()):
            if m.get("reemplaza") == victima:
                clon = m
    check(clon is not None, f"apareció el clon {clon and clon['origen']} con genes {clon and clon['genes']}")
    time.sleep(6)
    sum_vivas = gestor.vivas("SUM")
    check(len(sum_vivas) == 2, f"SUM vuelve a 2 células y no se crean más: {sum_vivas}")
    check(len(gestor.vivas()) == 4, f"total de células = 4: {gestor.vivas()}")
    procs.append(subprocess.Popen(["kill", str(clon["pid"])]))
    print("\nTodas las pruebas pasaron.")


if __name__ == "__main__":
    try:
        main()
    finally:
        for p in procs:
            p.terminate()
        time.sleep(0.5)
