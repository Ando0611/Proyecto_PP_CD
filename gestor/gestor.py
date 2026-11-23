"""
Gestor de Servicios - Calculadora Distribuida (arquitectura ADS)

Herramienta administrativa (GUI Tkinter) para modificar los genes activos de
las células servidor. Se conecta a cualquier nodo como entidad "gestor".

- Topología: se arma con los latidos que viajan por broadcast:
    HB_NODO -> nodos disponibles y sus conexiones (células conectadas)
    HB      -> genes activos de cada célula servidor
- Alta (SVC_ALTA): la célula carga el microservicio de disco y lo activa.
- Baja (SVC_BAJA): la célula desactiva y descarga el servicio.
- Modificar (SVC_MOD): la célula sustituye el gen de ese servicio por otro
  archivo (o el mismo archivo vuelto a leer de disco).

El sistema no depende del gestor: si se cierra, las células conservan sus
genes y siguen atendiendo.

Uso:
    python gestor.py --nodo 127.0.0.1:6001
"""

import argparse
import os
import queue
import socket
import sys
import threading
import time

os.environ.setdefault("TK_SILENCE_DEPRECATION", "1")

import tkinter as tk  # noqa: E402
from tkinter import messagebox, ttk  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from common import genes as microservicios  # noqa: E402
from common.protocol import (  # noqa: E402
    INTERVALO_HB, TIMEOUT_FALLA, enviar, make_conexion, mensaje, nuevo_id, parse_direccion, recibir,
)
from common.topologia import TablaCelulas  # noqa: E402


class GestorApp(tk.Tk):
    def __init__(self, nodo: str):
        super().__init__()
        self.gestor_id = f"GESTOR-{nuevo_id()[:4]}"
        self.title(f"Gestor de Servicios ADS - {self.gestor_id}")
        self.geometry("980x620")

        self.nodos: dict = {}            # id nodo -> {"conexiones": [...], "ts": ...}
        self.tabla = TablaCelulas()
        self.inbox: queue.Queue = queue.Queue()

        self._build_widgets()

        self.sock = socket.create_connection(parse_direccion(nodo))
        enviar(self.sock, make_conexion("gestor", self.gestor_id))
        threading.Thread(target=self._recibir, daemon=True).start()
        self.after(100, self._poll_inbox)
        self.after(int(INTERVALO_HB * 1000), self._refrescar_topologia)

    # ------------------------------------------------------------------ #
    def _build_widgets(self):
        self.status_var = tk.StringVar(value="Conectando...")
        ttk.Label(self, textvariable=self.status_var, padding=(10, 8)).pack(anchor="w")

        ttk.Label(self, text="Topología (seleccione una o varias células servidor)").pack(anchor="w", padx=10)
        self.arbol = ttk.Treeview(self, columns=("tipo", "genes", "estado", "pid"), height=14)
        self.arbol.heading("#0", text="Nodo / célula")
        self.arbol.heading("tipo", text="Tipo")
        self.arbol.heading("genes", text="Genes activos")
        self.arbol.heading("estado", text="Estado")
        self.arbol.heading("pid", text="PID")
        self.arbol.column("#0", width=200)
        self.arbol.column("tipo", width=90)
        self.arbol.column("genes", width=420)
        self.arbol.column("estado", width=120)
        self.arbol.column("pid", width=70)
        self.arbol.pack(fill="x", padx=10)

        self.resumen_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.resumen_var, padding=(10, 4)).pack(anchor="w")

        acciones = ttk.Frame(self, padding=10)
        acciones.pack(fill="x")
        ttk.Label(acciones, text="Microservicio en disco:").grid(row=0, column=0, sticky="w")
        self.archivo_var = tk.StringVar()
        self.combo_archivos = ttk.Combobox(acciones, textvariable=self.archivo_var, width=22, state="readonly")
        self.combo_archivos.grid(row=0, column=1, padx=5)
        ttk.Button(acciones, text="Actualizar lista", command=self._cargar_archivos).grid(row=0, column=2, padx=5)
        ttk.Button(acciones, text="Alta", command=lambda: self._orden("SVC_ALTA")).grid(row=0, column=3, padx=5)
        ttk.Button(acciones, text="Modificar / sustituir",
                   command=lambda: self._orden("SVC_MOD")).grid(row=0, column=4, padx=5)

        ttk.Label(acciones, text="Servicio:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.servicio_var = tk.StringVar()
        self.combo_servicios = ttk.Combobox(acciones, textvariable=self.servicio_var, width=22, state="readonly")
        self.combo_servicios.grid(row=1, column=1, padx=5, pady=(8, 0))
        ttk.Button(acciones, text="Baja", command=lambda: self._orden("SVC_BAJA")).grid(
            row=1, column=3, padx=5, pady=(8, 0))
        self._cargar_archivos()

        ttk.Label(self, text="Bitácora").pack(anchor="w", padx=10)
        self.bitacora = tk.Listbox(self)
        self.bitacora.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _log(self, text: str):
        print(f"[gestor:{self.gestor_id}] {text}", flush=True)
        self.bitacora.insert(0, text)

    def _cargar_archivos(self):
        archivos = microservicios.listar()
        self.combo_archivos["values"] = archivos
        if archivos and self.archivo_var.get() not in archivos:
            self.archivo_var.set(archivos[0])

    # ------------------------------------------------------------------ #
    # Órdenes a las células
    # ------------------------------------------------------------------ #
    def _orden(self, codigo: str):
        celulas = self.tabla.vivas()
        destinos = [i for i in self.arbol.selection() if i in celulas]
        if not destinos:
            messagebox.showwarning("Sin células", "Seleccione una o varias células servidor vivas.")
            return
        if codigo == "SVC_BAJA":
            campo = {"servicio": self.servicio_var.get()}
        else:
            campo = {"archivo": self.archivo_var.get()}
        if not next(iter(campo.values())):
            messagebox.showwarning("Falta dato", "Elija el microservicio o el servicio.")
            return
        for destino in destinos:
            enviar(self.sock, mensaje(codigo, self.gestor_id, destino=destino, **campo))
            self._log(f"{codigo} {next(iter(campo.values()))} -> {destino}")

    # ------------------------------------------------------------------ #
    # Topología
    # ------------------------------------------------------------------ #
    def _refrescar_topologia(self):
        for perdida, genes in self.tabla.revisar():
            self._log(f"La célula {perdida} ({', '.join(genes)}) dejó de latir")
        ahora = time.time()
        for nid in [n for n, d in self.nodos.items() if ahora - d["ts"] > TIMEOUT_FALLA]:
            del self.nodos[nid]
            self._log(f"El nodo {nid} dejó de latir")

        seleccion = set(self.arbol.selection())
        celulas = self.tabla.copia()
        self.arbol.delete(*self.arbol.get_children())
        ubicadas = set()
        for nid in sorted(self.nodos):
            self.arbol.insert("", "end", iid=f"nodo:{nid}", text=nid, values=("nodo", "", "disponible", ""),
                              open=True)
            for conexion in self.nodos[nid]["conexiones"]:
                entidad, eid = conexion.split(" ", 1)
                if entidad == "nodo":
                    continue
                if entidad == "servidor" and eid in celulas:
                    self._insertar_celula(f"nodo:{nid}", eid, celulas[eid])
                    ubicadas.add(eid)
                else:
                    self.arbol.insert(f"nodo:{nid}", "end", iid=f"{nid}:{eid}", text=eid,
                                      values=(entidad, "", "conectada", ""))
        # Células perdidas (ya no aparecen en las conexiones de su nodo)
        for cid, e in celulas.items():
            if cid not in ubicadas:
                padre = f"nodo:{e['nodo']}" if self.arbol.exists(f"nodo:{e['nodo']}") else ""
                self._insertar_celula(padre, cid, e)
        self.arbol.selection_set([i for i in seleccion if self.arbol.exists(i)])

        servicios = self.tabla.servicios()
        self.combo_servicios["values"] = servicios
        partes = []
        for s in servicios:
            vivas, requeridas = self.tabla.disponibilidad(s)
            partes.append(f"{s}: {vivas}/{requeridas}")
        self.resumen_var.set(f"Nodos: {len(self.nodos)} | Células servidor: {len(celulas)} | "
                             f"Disponibilidad (vivas/requeridas): {', '.join(partes) or '-'}")
        self.after(int(INTERVALO_HB * 1000), self._refrescar_topologia)

    def _insertar_celula(self, padre: str, cid: str, e: dict):
        genes = ", ".join(f"{s} v{e['versiones'].get(s, '?')} ({a})" for s, a in sorted(e["genes"].items()))
        estado = "PERDIDA" if e["estado"] == "perdida" else "viva"
        if e.get("reemplaza"):
            estado += f" (clon de {e['reemplaza']})"
        self.arbol.insert(padre, "end", iid=cid, text=cid,
                          values=("servidor", genes or "sin genes", estado, e.get("pid") or ""))

    # ------------------------------------------------------------------ #
    # Red
    # ------------------------------------------------------------------ #
    def _recibir(self):
        try:
            for msg in recibir(self.sock):
                self.inbox.put(msg)
        except OSError:
            pass
        self.inbox.put({"tipo": "desconectado"})

    def _poll_inbox(self):
        try:
            while True:
                self._handle_message(self.inbox.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self._poll_inbox)

    def _handle_message(self, msg: dict):
        if msg.get("tipo") == "conexion_ok":
            self.status_var.set(f"{self.gestor_id} conectado al nodo {msg['id']}")
            return
        if msg.get("tipo") == "desconectado":
            self.status_var.set("Desconectado del nodo")
            return
        codigo = msg.get("codigo")
        if codigo == "HB":
            self.tabla.actualizar(msg)
        elif codigo == "HB_NODO":
            self.nodos[msg["origen"]] = {"conexiones": msg["conexiones"], "ts": time.time()}
        elif codigo == "SVC_RES" and msg.get("destino") == self.gestor_id:
            estado = "OK" if msg["ok"] else "ERROR"
            self._log(f"{estado} {msg['orden']} en {msg['origen']}: {msg['detalle']}")


def main():
    parser = argparse.ArgumentParser(description="Gestor de Servicios")
    parser.add_argument("--nodo", required=True, help="Dirección host:puerto del nodo")
    args = parser.parse_args()
    GestorApp(args.nodo).mainloop()


if __name__ == "__main__":
    main()
