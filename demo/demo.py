"""
Demostración automática del tercer parcial.

Abre todo lo necesario y ejecuta los 8 escenarios del video uno por uno:

  - 4 nodos del Campo de Datos en malla completa (puertos 6001 a 6004)
  - 16 células servidor (una de cada operación por nodo) y 1 célula sin genes
  - 4 células GUI (una por nodo) y el Gestor de Servicios

Las GUI y el Gestor son las ventanas reales: el guion escribe en ellas los
operandos y oprime los botones (opción --control), así que todo se ve en
pantalla. En esta terminal se narra cada escenario y se muestra lo que se
observó en la red (folio, ACK, huella, resultados, clones).

Las bitácoras de nodos y células quedan en demo/logs/. Con --consolas
(macOS) se abre una ventana de Terminal por nodo y otra para las células.

Uso (desde la carpeta del proyecto):
    python3 demo/demo.py                 # Enter para pasar al siguiente escenario
    python3 demo/demo.py --auto 8        # avanza solo, 8 s entre escenarios
    python3 demo/demo.py --consolas      # además abre las consolas de nodos y células
"""

import argparse
import os
import queue
import signal
import socket
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from common.protocol import enviar, make_conexion, recibir, texto_huella  # noqa: E402

LOGS = os.path.join(ROOT, "demo", "logs")
BASE = 6001
GENES = ["SUM_v1.py", "SUB_v1.py", "MUL_v1.py", "DIV_v1.py"]

procs = []        # todo lo que lanza el guion
por_pid = {}      # pid -> Popen (para saber si una célula terminó)
ventanas = {}     # "gui1".."gui4", "gestor" -> Popen con stdin
args = None


# ---------------------------------------------------------------------- #
# Lanzar procesos
# ---------------------------------------------------------------------- #
def lanzar(log, *argv, control=False):
    salida = open(os.path.join(LOGS, f"{log}.log"), "a")
    p = subprocess.Popen([sys.executable, "-u", *argv], cwd=ROOT, stdout=salida,
                         stderr=subprocess.STDOUT, text=True,
                         stdin=subprocess.PIPE if control else subprocess.DEVNULL)
    procs.append(p)
    por_pid[p.pid] = p
    return p


def lanzar_nodo(n, vecinos):
    p = lanzar(f"N{n}", "node/node.py", "--id", f"N{n}", "--port", str(BASE + n - 1),
               *(["--vecinos", *[f"127.0.0.1:{BASE + v - 1}" for v in vecinos]] if vecinos else []))
    consola(f"N{n}")
    time.sleep(0.5)
    return p


def lanzar_celula(n, *genes):
    return lanzar("servidores", "server/server.py", "--nodo", f"127.0.0.1:{BASE + n - 1}",
                  *(["--genes", *genes] if genes else []))


def consola(log):
    """Con --consolas (macOS) abre una Terminal que muestra la bitácora."""
    if not args.consolas:
        return
    ruta = os.path.join(LOGS, f"{log}.log")
    open(ruta, "a").close()
    cmd = (f"clear; echo {log}; tail -n +1 -f '{ruta}' & T=$!; "
           f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done; kill $T; exit")
    try:
        subprocess.run(["osascript", "-e", f'tell application "Terminal" to do script "{cmd}"'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError:
        pass


def ordenar(ventana, linea):
    p = ventanas[ventana]
    p.stdin.write(linea + "\n")
    p.stdin.flush()


def pantalla():
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        w, h = r.winfo_screenwidth(), r.winfo_screenheight()
        r.destroy()
        return w, h
    except Exception:  # noqa: BLE001
        return 1440, 900


def apagar():
    for p in ventanas.values():
        try:
            p.stdin.close()
        except Exception:  # noqa: BLE001
            pass
    for p in procs:
        if p.poll() is None:
            p.terminate()
    # clones lanzados por la autorrecuperación (no son hijos de este guion)
    subprocess.run(["pkill", "-f", f"server/server.py --nodo 127.0.0.1:{str(BASE)[:3]}"],
                   check=False)


# ---------------------------------------------------------------------- #
# Observador: se conecta a un nodo y registra lo que circula por la red
# ---------------------------------------------------------------------- #
class Observador:
    def __init__(self, puerto):
        self.id = "GUION-demo"
        self.sock = socket.create_connection(("127.0.0.1", puerto))
        enviar(self.sock, make_conexion("gestor", self.id))
        self.celulas = {}   # id -> (HB, ts)
        self.nodos = {}     # id -> (conexiones, ts)
        self.msgs = []      # (ts, msg) de solicitudes, ACK, respuestas y órdenes
        self.lock = threading.Lock()
        threading.Thread(target=self._leer, daemon=True).start()

    def _leer(self):
        try:
            for m in recibir(self.sock):
                c = m.get("codigo", "")
                ahora = time.time()
                with self.lock:
                    if c == "HB":
                        self.celulas[m["origen"]] = (m, ahora)
                    elif c == "HB_NODO":
                        self.nodos[m["origen"]] = (m["conexiones"], ahora)
                    elif c:
                        self.msgs.append((ahora, m))
        except OSError:
            pass

    def vivas(self, servicio=None, nodo=None):
        ahora = time.time()
        with self.lock:
            return sorted(c for c, (m, t) in self.celulas.items()
                          if ahora - t < 2.5 and m.get("genes") is not None
                          and (servicio is None or servicio in m["genes"])
                          and (nodo is None or m.get("nodo") == nodo))

    def hb(self, cid):
        with self.lock:
            return self.celulas.get(cid, (None, 0))

    def nodos_vivos(self):
        ahora = time.time()
        with self.lock:
            return sorted(n for n, (c, t) in self.nodos.items() if ahora - t < 3)

    def gui_de(self, nodo):
        with self.lock:
            con = self.nodos.get(nodo, ([], 0))[0]
        guis = [c.split(" ", 1)[1] for c in con if c.startswith("gui ")]
        return guis[0] if guis else None

    def buscar(self, pred, desde=0, con_ts=False):
        with self.lock:
            return [(t, m) if con_ts else m for t, m in self.msgs if t >= desde and pred(m)]


def esperar(cond, timeout):
    fin = time.time() + timeout
    while time.time() < fin:
        r = cond()
        if r:
            return r
        time.sleep(0.2)
    return None


# ---------------------------------------------------------------------- #
# Narración
# ---------------------------------------------------------------------- #
def titulo(texto):
    print("\n" + "=" * 78)
    print(texto)
    print("=" * 78)


def decir(texto):
    print(f"  {texto}", flush=True)


def pausa(texto="siguiente paso"):
    if args.auto is not None:
        time.sleep(args.auto)
    else:
        input(f"\n  [Enter] {texto}... ")


def evento(obs, gui_id, desde):
    """Muestra el evento más reciente de una GUI según lo observado en la red."""
    reqs = obs.buscar(lambda m: m.get("codigo", "").endswith("_REQ") and m.get("origen") == gui_id, desde)
    if not reqs:
        decir(f"{gui_id}: no se observó la solicitud")
        return None
    req = reqs[-1]
    folio = req["folio"]
    acks = obs.buscar(lambda m: m.get("codigo") == "ACK" and m.get("folio") == folio, con_ts=True)
    conf = obs.buscar(lambda m: m.get("codigo") == "EVT_CONF" and m.get("folio") == folio, con_ts=True)
    res = obs.buscar(lambda m: m.get("codigo", "").endswith("_RES") and m.get("folio") == folio)
    # un ACK que llega después de EVT_CONF ya no cuenta: la GUI lo ignora
    limite = conf[0][0] if conf else float("inf")
    tardios = [m for t, m in acks if t > limite]
    acks = [m for t, m in acks if t <= limite]
    decir(f"Folio {folio} | Código de Contenido {req['codigo']} | {req['a']} y {req['b']}")
    decir(f"  ACK ({len(acks)}): " + ", ".join(f"{a['origen']} [{a['gen']}]" for a in acks))
    if tardios:
        decir("  ACK tardío (la GUI lo ignora): " + ", ".join(a["origen"] for a in tardios))
    if conf:
        decir(f"  EVT_CONF: ejecutora {conf[-1][1]['destino']}")
    else:
        decir("  Sin EVT_CONF: el evento no se confirmó (Min. # de ACK no alcanzado)")
    if res:
        r = res[-1]
        decir(f"  Respuesta {r['codigo']} = {r['resultado']} por {r['origen']} [{r['gen']}] "
              f"para {r['destino']}")
        decir(f"  Huella: {texto_huella(r['huella'])}")
    return {"folio": folio, "acks": [a["origen"] for a in acks], "res": res[-1] if res else None}


# ---------------------------------------------------------------------- #
# Guion
# ---------------------------------------------------------------------- #
def preparar():
    for puerto in range(BASE, BASE + 5):
        try:
            socket.create_connection(("127.0.0.1", puerto), timeout=0.3).close()
            sys.exit(f"El puerto {puerto} ya está en uso. Cierre la demostración anterior con:\n"
                     f"  pkill -f node/node.py; pkill -f server/server.py")
        except OSError:
            pass
    os.makedirs(LOGS, exist_ok=True)
    for f in os.listdir(LOGS):
        if f.endswith(".log"):
            os.remove(os.path.join(LOGS, f))

    titulo("Arranque: Campo de Datos con 4 nodos en malla completa")
    for n in range(1, 5):
        lanzar_nodo(n, list(range(1, n)))
        decir(f"Nodo N{n} en el puerto {BASE + n - 1}")
    consola("servidores")
    for n in range(1, 5):
        for gen in GENES:
            lanzar_celula(n, gen)
    decir("16 células servidor: una de SUM, SUB, MUL y DIV en cada nodo")
    lanzar_celula(1)
    decir("1 célula servidor SIN genes en N1 (para el escenario 4)")

    obs = Observador(BASE)
    if not esperar(lambda: len(obs.vivas()) >= 17, 20):
        decir(f"Advertencia: solo se ven {len(obs.vivas())} células")

    w, h = pantalla()
    w2, h2 = w // 2, (h - 80) // 2
    posiciones = [(0, 30), (w2, 30), (0, 50 + h2), (w2, 50 + h2)]
    for i, (x, y) in enumerate(posiciones, start=1):
        ventanas[f"gui{i}"] = lanzar(f"gui{i}", "client/client.py", "--nodo", f"127.0.0.1:{BASE + i - 1}",
                                     "--control", "--geometria", f"{w2}x{h2 - 30}+{x}+{y}", control=True)
    ventanas["gestor"] = lanzar("gestor", "gestor/gestor.py", "--nodo", f"127.0.0.1:{BASE + 2}",
                                "--control", "--geometria", f"{w2}x{h - 160}+{w // 4}+60", control=True)
    decir("4 GUI (una por nodo) y el Gestor de Servicios (conectado a N3)")

    guis = {}
    for i in range(1, 5):
        guis[i] = esperar(lambda i=i: obs.gui_de(f"N{i}"), 15)
    time.sleep(3)  # las GUI necesitan unos latidos para conocer a las células
    decir("GUI por nodo: " + ", ".join(f"N{i}={g}" for i, g in guis.items()))
    decir(f"Nodos vivos: {obs.nodos_vivos()} | células servidor vivas: {len(obs.vivas())}")
    decir("Bitácoras de nodos y células: demo/logs/")
    return obs, guis


def escenario_1(obs, guis):
    titulo("Escenario 1 - Operación normal con foliado")
    decir("La GUI 1 (N1) pide 5 + 3. Observe en su tabla: folio, Código SUM_REQ, ACK,")
    decir("estado y resultado; en su bitácora la huella. Las demás GUI no muestran nada.")
    pausa("enviar la operación")
    ordenar("gui1", "frente")
    t = time.time()
    ordenar("gui1", "op 5 + 3")
    time.sleep(3)
    evento(obs, guis[1], t)
    otras = obs.buscar(lambda m: m.get("codigo", "").endswith("_RES") and m.get("destino") != guis[1], t)
    decir(f"Respuestas dirigidas a otras GUI en este escenario: {len(otras)}")


def escenario_2(obs, guis):
    titulo("Escenario 2 - Solicitudes simultáneas")
    decir("Las 4 GUI envían una operación distinta al mismo tiempo.")
    decir("Cada una debe mostrar solo el resultado de su propio folio.")
    pausa("enviar las 4 operaciones")
    t = time.time()
    for i, op in enumerate(["10 * 2", "9 - 4", "8 / 2", "7 + 1"], start=1):
        ordenar(f"gui{i}", "frente")
        ordenar(f"gui{i}", f"op {op}")
    time.sleep(3.5)
    for i in range(1, 5):
        decir(f"GUI {i} ({guis[i]}):")
        evento(obs, guis[i], t)


def escenario_3(obs, guis):
    titulo("Escenario 3 - Min. # de ACK y tolerancia a fallas")
    victima = obs.vivas("SUM")[0]
    hb, _ = obs.hb(victima)
    decir(f"Se suspende la célula {victima} (SUM, pid {hb['pid']}) para que no envíe ACK")
    decir("y la GUI 2 pide 2 + 2 con Min. # de ACK 2: deben llegar 3 de 4 ACK,")
    decir("la bitácora indica qué célula faltó y el evento continúa.")
    pausa("suspender la célula y enviar")
    ordenar("gui2", "frente")
    # se suspende justo después de un latido para reanudarla antes de que la den por perdida
    _, ts0 = obs.hb(victima)
    esperar(lambda: obs.hb(victima)[1] > ts0, 3)
    os.kill(hb["pid"], signal.SIGSTOP)
    t = time.time()
    ordenar("gui2", "op 2 + 2")
    time.sleep(1.5)
    os.kill(hb["pid"], signal.SIGCONT)
    time.sleep(2)
    ev = evento(obs, guis[2], t)
    if ev:
        decir(f"Faltó el ACK de {victima}: {victima not in ev['acks']}")
    decir(f"La célula {victima} se reanudó.")

    decir("")
    decir("Ahora la GUI 2 sube su Min. # de ACK a 5. Solo hay 4 células SUM,")
    decir("así que el evento debe quedar RECHAZADO.")
    pausa("enviar con Min. # de ACK 5")
    ordenar("gui2", "minack 5")
    t = time.time()
    ordenar("gui2", "op 2 + 2")
    time.sleep(2.5)
    evento(obs, guis[2], t)
    ordenar("gui2", "minack 2")
    decir("La GUI 2 vuelve a Min. # de ACK 2.")


def escenario_4(obs, guis):
    titulo("Escenario 4 - Carga dinámica de microservicios")
    nueva = [c for c in obs.vivas() if not obs.hb(c)[0]["genes"]][0]
    decir(f"La célula {nueva} arrancó sin genes (en el Gestor: 'sin genes').")
    decir("Primero la GUI 1 pide 6 * 7: solo las 4 células MUL dan ACK.")
    pausa("enviar 6 * 7")
    ordenar("gui1", "frente")
    t = time.time()
    ordenar("gui1", "op 6 * 7")
    time.sleep(3)
    evento(obs, guis[1], t)

    decir("")
    decir(f"Desde el Gestor se da de alta MUL_v1.py en {nueva}: la célula lo carga")
    decir("de disco a memoria sin cambiar su programa base.")
    pausa("dar de alta el servicio")
    ordenar("gestor", "frente")
    t = time.time()
    ordenar("gestor", f"alta {nueva} MUL_v1.py")
    r = esperar(lambda: obs.buscar(lambda m: m.get("codigo") == "SVC_RES" and m["origen"] == nueva, t), 5)
    if r:
        decir(f"Respuesta de la célula: {r[-1]['detalle']}")
    time.sleep(2)
    decir("La GUI 1 vuelve a pedir 6 * 7: ahora deben llegar 5 ACK, incluida la nueva.")
    pausa("enviar 6 * 7")
    ordenar("gui1", "frente")
    t = time.time()
    ordenar("gui1", "op 6 * 7")
    time.sleep(3)
    ev = evento(obs, guis[1], t)
    if ev:
        decir(f"{nueva} dio ACK: {nueva in ev['acks']}")
    return nueva


def escenario_5(obs, guis, nueva):
    titulo("Escenario 5 - Baja y modificación de un servicio")
    decir(f"Baja: el Gestor retira MUL de {nueva}. Deja de atender MUL_REQ.")
    pausa("dar de baja")
    ordenar("gestor", "frente")
    t = time.time()
    ordenar("gestor", f"baja {nueva} MUL")
    r = esperar(lambda: obs.buscar(lambda m: m.get("codigo") == "SVC_RES" and m["origen"] == nueva, t), 5)
    if r:
        decir(f"Respuesta de la célula: {r[-1]['detalle']}")
    time.sleep(2)
    ordenar("gui1", "frente")
    t = time.time()
    ordenar("gui1", "op 6 * 7")
    time.sleep(3)
    ev = evento(obs, guis[1], t)
    if ev:
        decir(f"{nueva} dio ACK: {nueva in ev['acks']}")

    decir("")
    sumas = obs.vivas("SUM")
    decir("Modificación: el Gestor sustituye SUM_v1.py por SUM_v2.py en las 4 células SUM")
    decir(f"({', '.join(sumas)}). La respuesta debe indicar SUM v2.0.")
    pausa("sustituir la versión")
    ordenar("gestor", "frente")
    t = time.time()
    ordenar("gestor", f"mod {','.join(sumas)} SUM_v2.py")
    esperar(lambda: len(obs.buscar(lambda m: m.get("codigo") == "SVC_RES", t)) >= len(sumas), 5)
    for m in obs.buscar(lambda m: m.get("codigo") == "SVC_RES", t):
        decir(f"{m['origen']}: {m['detalle']}")
    time.sleep(2)
    ordenar("gui3", "frente")
    t = time.time()
    ordenar("gui3", "op 1 + 1")
    time.sleep(3)
    evento(obs, guis[3], t)


def escenario_6(obs, guis):
    titulo("Escenario 6 - Falla y autorrecuperación")
    victima = obs.vivas("SUM")[-1]
    hb, _ = obs.hb(victima)
    decir(f"Se detiene (kill -9) la célula {victima} (SUM, nodo {hb['nodo']}, pid {hb['pid']}).")
    decir("En el Gestor aparecerá como PERDIDA y después su clon. En la consola de")
    decir("células: 'FALLA detectada', 'Responsable de recuperar' y 'Se detiene la clonación'.")
    pausa("matar la célula")
    ordenar("gestor", "frente")
    t = time.time()
    os.kill(hb["pid"], signal.SIGKILL)
    clon = esperar(lambda: [c for c in obs.vivas() if obs.hb(c)[0].get("reemplaza") == victima], 30)
    if clon:
        dt = time.time() - t
        esperar(lambda: obs.hb(clon[0])[0].get("nodo"), 3)
        m = obs.hb(clon[0])[0]
        decir(f"Clon {clon[0]} en {m['nodo']} con genes {m['genes']} "
              f"apareció {dt:.1f} s después de la falla")
    else:
        decir("No apareció el clon en 30 s")
    decir(f"Células SUM vivas: {obs.vivas('SUM')}")
    return victima


def escenario_7(obs, guis):
    titulo("Escenario 7 - Prevención del 'cáncer'")
    decir("Se espera 12 s más para comprobar que la clonación ya se detuvo.")
    pausa("esperar")
    time.sleep(12)
    decir(f"Células SUM vivas: {len(obs.vivas('SUM'))} {obs.vivas('SUM')}")
    decir(f"Total de células servidor: {len(obs.vivas())} (se arrancó con 17)")

    decir("")
    victima = obs.vivas("DIV")[0]
    hb, _ = obs.hb(victima)
    decir(f"Caso extremo: se suspende {victima} (DIV) hasta que el sistema la clone y")
    decir("luego se reanuda. La original debe retirarse sola para no quedar con 5 DIV.")
    pausa("suspender la célula")
    os.kill(hb["pid"], signal.SIGSTOP)
    clon = esperar(lambda: [c for c in obs.vivas() if obs.hb(c)[0].get("reemplaza") == victima], 30)
    decir(f"Clon que la reemplaza: {clon[0] if clon else 'no apareció'}")
    decir(f"Se reanuda {victima}...")
    os.kill(hb["pid"], signal.SIGCONT)
    p = por_pid.get(hb["pid"])
    termino = esperar(lambda: p.poll() is not None, 8) if p else None
    decir(f"{victima} se retiró sola: {bool(termino)}")
    time.sleep(3)
    decir(f"Células DIV vivas: {len(obs.vivas('DIV'))} {obs.vivas('DIV')}")


def escenario_8(obs, guis):
    titulo("Escenario 8 - Cambio de topología")
    decir("Se agrega el nodo N5 (puerto 6005) y una célula sin genes conectada a él.")
    decir("El Gestor debe mostrar el nuevo nodo y la nueva célula.")
    pausa("agregar el nodo")
    ordenar("gestor", "frente")
    n5 = lanzar_nodo(5, [1, 2, 3, 4])
    lanzar_celula(5)
    esperar(lambda: "N5" in obs.nodos_vivos() and obs.vivas(nodo="N5"), 15)
    time.sleep(1.5)
    decir(f"Nodos vivos: {obs.nodos_vivos()}")
    nueva = obs.vivas(nodo="N5")
    decir(f"Células en N5: {nueva}")
    if not nueva:
        return
    nueva = nueva[0]

    decir("")
    decir(f"Con la topología nueva, el Gestor da de alta DIV_v1.py en {nueva}.")
    pausa("dar de alta")
    t = time.time()
    ordenar("gestor", f"alta {nueva} DIV_v1.py")
    r = esperar(lambda: obs.buscar(lambda m: m.get("codigo") == "SVC_RES" and m["origen"] == nueva, t), 5)
    if r:
        decir(f"Respuesta de la célula: {r[-1]['detalle']}")
    time.sleep(2)
    decir(f"Células DIV vivas: {len(obs.vivas('DIV'))}")

    decir("")
    decir("Ahora se retira el nodo N5. Su célula pierde la conexión y termina; las")
    decir("demás células la detectan y la clonan en otro nodo.")
    pausa("retirar el nodo N5")
    t = time.time()
    n5.terminate()
    clon = esperar(lambda: [c for c in obs.vivas() if obs.hb(c)[0].get("reemplaza") == nueva], 30)
    time.sleep(1.5)
    decir(f"Nodos vivos: {obs.nodos_vivos()}")
    if clon:
        m = obs.hb(clon[0])[0]
        decir(f"Clon {clon[0]} en {m['nodo']} con genes {m['genes']} "
              f"({time.time() - t:.1f} s después)")
    decir(f"Células DIV vivas: {len(obs.vivas('DIV'))} {obs.vivas('DIV')}")


def main():
    global args
    parser = argparse.ArgumentParser(description="Demostración automática del tercer parcial")
    parser.add_argument("--auto", type=float, metavar="SEG",
                        help="avanzar solo, esperando SEG segundos en cada pausa")
    parser.add_argument("--consolas", action="store_true",
                        help="(macOS) abrir una Terminal por nodo y otra para las células")
    args = parser.parse_args()

    try:
        obs, guis = preparar()
        pausa("empezar con el escenario 1")
        escenario_1(obs, guis)
        escenario_2(obs, guis)
        escenario_3(obs, guis)
        nueva = escenario_4(obs, guis)
        escenario_5(obs, guis, nueva)
        escenario_6(obs, guis)
        escenario_7(obs, guis)
        escenario_8(obs, guis)
        titulo("Fin de la demostración")
        pausa("cerrar todo")
    except KeyboardInterrupt:
        pass
    finally:
        apagar()
        print("\nTodo cerrado.")


if __name__ == "__main__":
    main()
