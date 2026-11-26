"""
Célula cliente (GUI) - Calculadora Distribuida (arquitectura ADS)

Aplicación de escritorio hecha con Tkinter. Captura los operandos y la
operación, genera la solicitud y muestra la respuesta. No calcula nada.

Protocolo de foliado. Cada solicitud es un EVENTO con folio propio
"<id GUI>-<consecutivo>":

  1. Inicio          la GUI envía <S>_REQ con folio y huella.          INICIADO
  2. Confirmación    las células con el gen S activo responden ACK. Al
                     cerrar la ventana de ACK, si llegaron al menos
                     Min. # de ACK, se envía EVT_CONF nombrando una
                     ejecutora. Si no, el evento se rechaza.           CONFIRMADO / RECHAZADO
  3. Procesamiento   la ejecutora calcula y envía <S>_RES.             PROCESANDO
                     Si no responde a tiempo se asigna a la siguiente
                     célula que dio ACK (tolerancia a fallas).
  4. Finalización    llega la respuesta con el folio; se envía EVT_FIN. FINALIZADO

La GUI solo atiende ACK y respuestas cuyo destino es ella y cuyo folio está
en su tabla de eventos; todo lo demás se ignora.

Uso:
    python client.py --nodo 127.0.0.1:6001 [--min-ack 2]

Opciones para la demostración automática (demo/demo.py):
    --control     lee órdenes por la entrada estándar y las ejecuta en la
                  ventana como si las escribiera el usuario:
                    op <a> <operación> <b>   llena los campos y envía
                    minack <n>               cambia el Min. # de ACK
                    frente                   pone la ventana al frente
    --geometria   tamaño y posición de la ventana, ej. 800x450+0+0
"""

import argparse
import os
import queue
import socket
import sys
import threading

# Silencia el aviso de Tk obsoleto en el Python del sistema en macOS.
os.environ.setdefault("TK_SILENCE_DEPRECATION", "1")

import tkinter as tk  # noqa: E402
from tkinter import messagebox, ttk  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from common.protocol import (  # noqa: E402
    INTERVALO_HB, MIN_ACK, SERVICIOS, TIMEOUT_PROCESO, VENTANA_ACK, enviar, make_conexion,
    make_solicitud, mensaje, nuevo_id, parse_direccion, recibir, texto_huella,
)
from common.topologia import TablaCelulas  # noqa: E402

COLUMNAS = ("folio", "operacion", "codigo", "ack", "estado", "resultado")


class ClientApp(tk.Tk):
    def __init__(self, nodo: str, min_ack: int, control: bool = False, geometria: str = None):
        super().__init__()
        self.cell_id = f"GUI-{nuevo_id()[:4]}"
        self.min_ack = min_ack
        self.title(f"Calculadora ADS - {self.cell_id}")
        self.geometry(geometria or "980x560")

        self.consecutivo = 0
        self.eventos: dict = {}          # folio -> datos del evento
        self.tabla = TablaCelulas()      # células servidor conocidas por sus latidos
        self.inbox: queue.Queue = queue.Queue()

        self._build_widgets()

        self.sock = socket.create_connection(parse_direccion(nodo))
        enviar(self.sock, make_conexion("gui", self.cell_id))
        threading.Thread(target=self._recibir, daemon=True).start()
        if control:
            threading.Thread(target=self._leer_control, daemon=True).start()
        self.after(100, self._poll_inbox)
        self.after(int(INTERVALO_HB * 1000), self._revisar_tabla)

    # ------------------------------------------------------------------ #
    # Interfaz
    # ------------------------------------------------------------------ #
    def _build_widgets(self):
        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")

        self.status_var = tk.StringVar(value="Conectando...")
        ttk.Label(top, textvariable=self.status_var).grid(row=0, column=0, columnspan=7, sticky="w", pady=(0, 8))

        ttk.Label(top, text="Operando A:").grid(row=1, column=0, sticky="w")
        self.entry_a = ttk.Entry(top, width=12)
        self.entry_a.grid(row=1, column=1, padx=5)

        ttk.Label(top, text="Operación:").grid(row=1, column=2, sticky="w")
        self.op_var = tk.StringVar(value="+")
        ttk.Combobox(
            top, textvariable=self.op_var, values=list(SERVICIOS), width=4, state="readonly"
        ).grid(row=1, column=3, padx=5)

        ttk.Label(top, text="Operando B:").grid(row=1, column=4, sticky="w")
        self.entry_b = ttk.Entry(top, width=12)
        self.entry_b.grid(row=1, column=5, padx=5)

        ttk.Button(top, text="Enviar operación", command=self._on_send).grid(row=1, column=6, padx=10)

        self.result_var = tk.StringVar(value="Resultado:")
        ttk.Label(top, textvariable=self.result_var, font=("TkDefaultFont", 14, "bold")).grid(
            row=2, column=0, columnspan=7, sticky="w", pady=(8, 0)
        )

        # Tabla de eventos (uno por folio de esta GUI)
        ttk.Label(self, text="Eventos de esta GUI").pack(anchor="w", padx=10)
        self.arbol = ttk.Treeview(self, columns=COLUMNAS, show="headings", height=8)
        anchos = {"folio": 130, "operacion": 130, "codigo": 80, "ack": 140, "estado": 110, "resultado": 340}
        for col in COLUMNAS:
            self.arbol.heading(col, text=col.capitalize())
            self.arbol.column(col, width=anchos[col], anchor="w")
        self.arbol.pack(fill="x", padx=10)

        # Bitácora con el detalle de cada paso (folio, huella, ACK, ...)
        ttk.Label(self, text="Bitácora").pack(anchor="w", padx=10, pady=(8, 0))
        self.bitacora = tk.Listbox(self)
        self.bitacora.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _log(self, text: str):
        print(f"[gui:{self.cell_id}] {text}", flush=True)
        self.bitacora.insert(0, text)

    def _refrescar(self, folio: str):
        ev = self.eventos[folio]
        ack = f"{len(ev['acks'])}/{len(ev['esperadas'])} (mín {self.min_ack})"
        valores = (folio, ev["operacion"], ev["codigo"], ack, ev["estado"], ev.get("resultado", ""))
        if self.arbol.exists(folio):
            self.arbol.item(folio, values=valores)
        else:
            self.arbol.insert("", 0, iid=folio, values=valores)

    def _enviar(self, msg: dict) -> bool:
        try:
            enviar(self.sock, msg)
            return True
        except OSError as exc:
            messagebox.showerror("Sin conexión", str(exc))
            return False

    # ------------------------------------------------------------------ #
    # Protocolo de foliado
    # ------------------------------------------------------------------ #
    def _on_send(self):
        try:
            a = float(self.entry_a.get())
            b = float(self.entry_b.get())
        except ValueError:
            messagebox.showerror("Datos inválidos", "Los operandos deben ser números.")
            return

        op = self.op_var.get()
        self.consecutivo += 1
        folio = f"{self.cell_id}-{self.consecutivo:04d}"
        solicitud = make_solicitud(self.cell_id, folio, op, a, b)
        servicio = SERVICIOS[op]
        self.eventos[folio] = {
            "operacion": f"{a} {op} {b}", "codigo": solicitud["codigo"], "solicitud": solicitud,
            "esperadas": self.tabla.esperadas(servicio), "acks": [], "candidatas": [],
            "estado": "INICIADO", "intento": 0,
        }
        if not self._enviar(solicitud):
            return
        self._refrescar(folio)
        self._log(f"[{folio}] INICIO {solicitud['codigo']} {a} {op} {b} | huella "
                  f"{texto_huella(solicitud['huella'])} | se esperan ACK de "
                  f"{self.eventos[folio]['esperadas'] or 'ninguna célula conocida'}")
        self.after(int(VENTANA_ACK * 1000), self._cerrar_ack, folio)

    def _recibir_ack(self, msg: dict):
        ev = self.eventos[msg["folio"]]
        if ev["estado"] != "INICIADO" or msg["origen"] in ev["acks"]:
            return
        ev["acks"].append(msg["origen"])
        self._refrescar(msg["folio"])
        self._log(f"[{msg['folio']}] ACK de {msg['origen']} ({msg['gen']}) | huella "
                  f"{texto_huella(msg['huella'])}")
        # Si ya contestaron todas las esperadas no hace falta esperar la ventana
        if len(ev["acks"]) >= self.min_ack and set(ev["esperadas"]) <= set(ev["acks"]):
            self._cerrar_ack(msg["folio"])

    def _cerrar_ack(self, folio: str):
        ev = self.eventos[folio]
        if ev["estado"] != "INICIADO":
            return
        ausentes = sorted(set(ev["esperadas"]) - set(ev["acks"]))
        texto_aus = f" | sin ACK: {', '.join(ausentes)}" if ausentes else ""
        if len(ev["acks"]) < self.min_ack:
            ev["estado"] = "RECHAZADO"
            ev["resultado"] = f"No se alcanzó el Min. # de ACK ({len(ev['acks'])}/{self.min_ack})"
            self._log(f"[{folio}] RECHAZADO: {len(ev['acks'])} ACK, mínimo {self.min_ack}{texto_aus}")
            self._finalizar(folio)
            return
        ev["estado"] = "CONFIRMADO"
        ev["candidatas"] = list(ev["acks"])
        self._log(f"[{folio}] CONFIRMADO con {len(ev['acks'])} ACK (mínimo {self.min_ack}){texto_aus}")
        self._asignar(folio)

    def _asignar(self, folio: str):
        ev = self.eventos[folio]
        if not ev["candidatas"]:
            ev["estado"] = "FALLIDO"
            ev["resultado"] = "Ninguna célula que dio ACK respondió"
            self._log(f"[{folio}] FALLIDO: ninguna célula que dio ACK respondió")
            self._finalizar(folio)
            return
        ejecutora = ev["candidatas"].pop(0)
        ev["intento"] += 1
        ev["estado"] = "PROCESANDO"
        ev["ejecutora"] = ejecutora
        self._refrescar(folio)
        self._enviar(mensaje("EVT_CONF", self.cell_id, folio=folio, destino=ejecutora,
                             intento=ev["intento"]))
        self._log(f"[{folio}] EVT_CONF: ejecutora {ejecutora} (intento {ev['intento']})")
        self.after(int(TIMEOUT_PROCESO * 1000), self._verificar_proceso, folio, ev["intento"])

    def _verificar_proceso(self, folio: str, intento: int):
        ev = self.eventos[folio]
        if ev["estado"] == "PROCESANDO" and ev["intento"] == intento:
            self._log(f"[{folio}] {ev['ejecutora']} no respondió a tiempo; se reasigna")
            self._asignar(folio)

    def _recibir_respuesta(self, msg: dict):
        folio = msg["folio"]
        ev = self.eventos[folio]
        if ev["estado"] != "PROCESANDO":
            self._log(f"[{folio}] respuesta tardía de {msg['origen']} ignorada (evento {ev['estado']})")
            return
        ev["estado"] = "FINALIZADO"
        ev["resultado"] = f"{msg['resultado']}  (por {msg['origen']}, {msg['gen']})"
        self.result_var.set(f"Resultado [{folio}]: {ev['operacion']} = {msg['resultado']}")
        self._log(f"[{folio}] {msg['codigo']} de {msg['origen']} con {msg['gen']}: "
                  f"{ev['operacion']} = {msg['resultado']} | huella {texto_huella(msg['huella'])}")
        self._finalizar(folio)

    def _finalizar(self, folio: str):
        self._refrescar(folio)
        self._enviar(mensaje("EVT_FIN", self.cell_id, folio=folio))
        self._log(f"[{folio}] FIN del evento: {self.eventos[folio]['estado']}")

    # ------------------------------------------------------------------ #
    # Red: se lee en un hilo aparte; la GUI procesa los mensajes con after()
    # ------------------------------------------------------------------ #
    def _recibir(self):
        try:
            for msg in recibir(self.sock):
                self.inbox.put(msg)
        except OSError:
            pass
        self.inbox.put({"tipo": "desconectado"})

    def _leer_control(self):
        for linea in sys.stdin:
            if linea.strip():
                self.inbox.put({"tipo": "control", "linea": linea.strip()})

    def _control(self, linea: str):
        """Órdenes de la demostración automática: actúan sobre la propia ventana."""
        partes = linea.split()
        if partes[0] == "op" and len(partes) == 4:
            self.entry_a.delete(0, "end")
            self.entry_a.insert(0, partes[1])
            self.op_var.set(partes[2])
            self.entry_b.delete(0, "end")
            self.entry_b.insert(0, partes[3])
            self._on_send()
        elif partes[0] == "minack" and len(partes) == 2:
            self.min_ack = int(partes[1])
            self.status_var.set(f"Célula {self.cell_id} | Min. # de ACK: {self.min_ack}")
            self._log(f"Min. # de ACK cambiado a {self.min_ack}")
        elif partes[0] == "frente":
            self.lift()
            self.attributes("-topmost", True)
            self.after(500, lambda: self.attributes("-topmost", False))

    def _poll_inbox(self):
        try:
            while True:
                self._handle_message(self.inbox.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self._poll_inbox)

    def _revisar_tabla(self):
        for perdida, genes in self.tabla.revisar():
            self._log(f"La célula {perdida} ({', '.join(genes)}) dejó de latir")
        self.after(int(INTERVALO_HB * 1000), self._revisar_tabla)

    def _handle_message(self, msg: dict):
        if msg.get("tipo") == "conexion_ok":
            self.status_var.set(f"Célula {self.cell_id} conectada al nodo {msg['id']} | "
                                f"Min. # de ACK: {self.min_ack}")
            return
        if msg.get("tipo") == "desconectado":
            self.status_var.set("Desconectado del nodo")
            return
        if msg.get("tipo") == "control":
            self._control(msg["linea"])
            return

        codigo = msg.get("codigo", "")
        if codigo == "HB":
            self.tabla.actualizar(msg)
            return
        # Foliado: solo lo dirigido a esta GUI y con un folio propio
        if msg.get("destino") != self.cell_id or msg.get("folio") not in self.eventos:
            return
        if codigo == "ACK":
            self._recibir_ack(msg)
        elif codigo.endswith("_RES"):
            self._recibir_respuesta(msg)


def main():
    parser = argparse.ArgumentParser(description="Célula cliente (GUI) de la calculadora")
    parser.add_argument("--nodo", required=True, help="Dirección host:puerto del nodo")
    parser.add_argument("--min-ack", type=int, default=MIN_ACK,
                        help=f"Min. # de ACK para aceptar un evento (por omisión {MIN_ACK})")
    parser.add_argument("--control", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--geometria", help=argparse.SUPPRESS)
    args = parser.parse_args()

    ClientApp(args.nodo, args.min_ack, args.control, args.geometria).mainloop()


if __name__ == "__main__":
    main()
