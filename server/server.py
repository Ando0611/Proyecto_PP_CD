"""
Célula servidor - Calculadora Distribuida (arquitectura ADS)

El programa base NO contiene la lógica de suma, resta, multiplicación ni
división. La funcionalidad vive en sus GENES ACTIVOS: microservicios que se
cargan desde la carpeta `microservicios/` en tiempo de ejecución.

- Puede arrancar sin genes (lo normal) y recibir altas, bajas y
  modificaciones desde el Gestor de Servicios (SVC_ALTA, SVC_BAJA, SVC_MOD).
- Foliado: ante un <S>_REQ, si tiene el gen S activo responde ACK con el
  folio. Solo calcula si la GUI la nombra ejecutora en EVT_CONF.
- Latido (HB): cada INTERVALO_HB segundos anuncia sus genes activos.
- Autorrecuperación: con los latidos de las demás células detecta cuándo una
  deja de latir teniendo genes activos. Una sola célula (elegida de forma
  determinista entre las vivas) la clona con los mismos genes. La clonación
  se detiene cuando el clon aparece (disponibilidad recuperada).

Uso:
    python server.py --nodo 127.0.0.1:6001
    python server.py --nodo 127.0.0.1:6001 --genes SUM_v1.py
"""

import argparse
import os
import socket
import subprocess
import sys
import threading
import time
import zlib
from collections import OrderedDict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from common import genes as microservicios  # noqa: E402
from common.protocol import (  # noqa: E402
    ESPERA_CLON, INTERVALO_HB, MAX_INTENTOS_CLON, enviar, make_conexion, mensaje,
    nuevo_id, parse_direccion, recibir, servicio_de, texto_huella,
)
from common.topologia import TablaCelulas  # noqa: E402

MAX_PENDIENTES = 1000


class Celula:
    def __init__(self, nodo_dir: str, reemplaza: str = None):
        self.cell_id = f"CEL-{nuevo_id()[:4]}"
        self.nodo_dir = nodo_dir
        self.nodo_id = None
        self.reemplaza = reemplaza
        self.genes: dict = {}                    # servicio -> Gen (genes activos)
        self.pendientes: OrderedDict = OrderedDict()  # folio -> solicitud con ACK enviado
        self.tabla = TablaCelulas(self.cell_id)
        self.lock = threading.Lock()
        self.sock = socket.create_connection(parse_direccion(nodo_dir))
        enviar(self.sock, make_conexion("servidor", self.cell_id))

    # ------------------------------------------------------------------ #
    def _enviar(self, msg: dict):
        with self.lock:
            enviar(self.sock, msg)

    def _log(self, text: str):
        print(f"[servidor:{self.cell_id}] {text}", flush=True)

    # ------------------------------------------------------------------ #
    # Carga dinámica de microservicios
    # ------------------------------------------------------------------ #
    def alta(self, archivo: str, sustituir: bool = False) -> str:
        gen = microservicios.cargar(archivo)  # localizar + cargar + validar
        anterior = self.genes.get(gen.servicio)
        if sustituir and anterior is None:
            raise ValueError(f"no tiene el servicio {gen.servicio} activo; use alta")
        if not sustituir and anterior is not None:
            raise ValueError(f"ya tiene {anterior} activo; use modificar")
        self.genes[gen.servicio] = gen          # activar
        if anterior:
            return f"gen {anterior} sustituido por {gen} (cargado de disco a memoria)"
        return f"gen {gen} cargado de disco a memoria y activado"

    def baja(self, servicio: str) -> str:
        gen = self.genes.pop(servicio, None)    # descargar
        if gen is None:
            raise ValueError(f"no tiene el servicio {servicio} activo")
        return f"gen {gen} desactivado y descargado de memoria"

    # ------------------------------------------------------------------ #
    # Recepción de mensajes
    # ------------------------------------------------------------------ #
    def ejecutar(self):
        threading.Thread(target=self._latir, daemon=True).start()
        threading.Thread(target=self._monitor, daemon=True).start()
        self._log(f"Iniciada (pid {os.getpid()}) | genes activos: {self._texto_genes()}"
                  + (f" | clon que reemplaza a {self.reemplaza}" if self.reemplaza else ""))
        try:
            for msg in recibir(self.sock):
                if msg.get("tipo") == "conexion_ok":
                    self.nodo_id = msg["id"]
                    self._log(f"Conectada al nodo {msg['id']}")
                    continue
                self._atender(msg)
        except OSError:
            pass
        self._log("Conexión con el nodo cerrada. Fin de la célula.")

    def _atender(self, msg: dict):
        codigo = msg.get("codigo", "")
        if codigo == "HB":
            self._recibir_hb(msg)
        elif codigo.endswith("_REQ"):
            self._solicitud(msg)
        elif codigo == "EVT_CONF" and msg.get("destino") == self.cell_id:
            self._procesar(msg)
        elif codigo == "EVT_FIN":
            self.pendientes.pop(msg["folio"], None)
        elif codigo == "CLON":
            self.tabla.marcar_recuperacion(msg["perdida"], msg["origen"])
            self._log(f"CLON: {msg['origen']} recupera a {msg['perdida']}; esta célula no clona")
        elif codigo in ("SVC_ALTA", "SVC_BAJA", "SVC_MOD") and msg.get("destino") == self.cell_id:
            self._orden_gestor(msg)

    # ------------------------------------------------------------------ #
    # Protocolo de foliado
    # ------------------------------------------------------------------ #
    def _solicitud(self, msg: dict):
        servicio = servicio_de(msg["codigo"])
        gen = self.genes.get(servicio)
        if gen is None:
            return  # no tiene el gen: este Código de Contenido no le corresponde
        self.pendientes[msg["folio"]] = msg
        while len(self.pendientes) > MAX_PENDIENTES:
            self.pendientes.popitem(last=False)
        ack = mensaje("ACK", self.cell_id, folio=msg["folio"], id_solicitud=msg["id"],
                      destino=msg["origen"], servicio=servicio, gen=str(gen),
                      huella_solicitud=msg["huella"])
        self._log(f"{msg['codigo']} folio {msg['folio']} (huella {texto_huella(msg['huella'])}): "
                  f"envía ACK")
        self._enviar(ack)

    def _procesar(self, conf: dict):
        solicitud = self.pendientes.get(conf["folio"])
        if solicitud is None:
            self._log(f"EVT_CONF folio {conf['folio']}: no se tiene la solicitud, se ignora")
            return
        servicio = servicio_de(solicitud["codigo"])
        gen = self.genes.get(servicio)
        if gen is None:
            self._log(f"EVT_CONF folio {conf['folio']}: el gen {servicio} ya no está activo")
            return
        try:
            resultado = gen.ejecutar(solicitud["a"], solicitud["b"])
        except Exception as exc:  # noqa: BLE001 - un gen defectuoso no tumba la célula
            resultado = f"Error en el microservicio: {exc}"
        respuesta = mensaje(servicio + "_RES", self.cell_id, folio=solicitud["folio"],
                            id_solicitud=solicitud["id"], destino=solicitud["origen"],
                            resultado=resultado, gen=str(gen))
        respuesta["huella"] = solicitud["huella"] + [self.cell_id]
        self._log(f"EVT_CONF folio {conf['folio']}: es la ejecutora, {gen} "
                  f"({solicitud['a']}, {solicitud['b']}) -> {respuesta['codigo']} {resultado}")
        self._enviar(respuesta)

    # ------------------------------------------------------------------ #
    # Gestor de servicios
    # ------------------------------------------------------------------ #
    def _orden_gestor(self, msg: dict):
        try:
            if msg["codigo"] == "SVC_ALTA":
                detalle = self.alta(msg["archivo"])
            elif msg["codigo"] == "SVC_MOD":
                detalle = self.alta(msg["archivo"], sustituir=True)
            else:
                detalle = self.baja(msg["servicio"])
            ok = True
        except Exception as exc:  # noqa: BLE001
            detalle, ok = f"error: {exc}", False
        self._log(f"{msg['codigo']} de {msg['origen']}: {detalle} | genes activos: {self._texto_genes()}")
        self._enviar(mensaje("SVC_RES", self.cell_id, destino=msg["origen"], ok=ok,
                             orden=msg["codigo"], detalle=detalle))
        self._enviar_hb()  # la topología se actualiza de inmediato

    # ------------------------------------------------------------------ #
    # Latidos y autorrecuperación
    # ------------------------------------------------------------------ #
    def _texto_genes(self) -> str:
        return ", ".join(str(g) for g in dict(self.genes).values()) or "ninguno"

    def _enviar_hb(self):
        activos = dict(self.genes)
        genes = {s: g.archivo for s, g in activos.items()}
        versiones = {s: g.version for s, g in activos.items()}
        hb = mensaje("HB", self.cell_id, nodo=self.nodo_id, genes=genes, versiones=versiones,
                     pid=os.getpid(), reemplaza=self.reemplaza)
        try:
            self._enviar(hb)
        except OSError:
            pass

    def _latir(self):
        while True:
            self._enviar_hb()
            time.sleep(INTERVALO_HB)

    def _recibir_hb(self, hb: dict):
        # Prevención del 'cáncer': si otra célula ya me reemplazó (o es un clon
        # duplicado de la misma célula perdida con id menor), me retiro.
        if hb.get("reemplaza") == self.cell_id or (
                self.reemplaza and hb.get("reemplaza") == self.reemplaza and hb["origen"] < self.cell_id):
            self._log(f"{hb['origen']} ya cubre esta capacidad; la célula se retira para no exceder "
                      f"la disponibilidad requerida")
            self.genes.clear()
            self._enviar_hb()  # latido sin genes: las demás no la cuentan como capacidad perdida
            os._exit(0)
        recuperada = self.tabla.actualizar(hb)
        if recuperada:
            for servicio in hb.get("genes", {}):
                vivas, requeridas = self.tabla.disponibilidad(servicio)
                vivas += servicio in self.genes
                requeridas += servicio in self.genes
                self._log(f"Clon {hb['origen']} reemplazó a {recuperada}: {servicio} disponibilidad "
                          f"{vivas}/{requeridas}. Se detiene la clonación de {recuperada}")

    def _monitor(self):
        ultimo = time.time()
        while True:
            time.sleep(INTERVALO_HB)
            ahora = time.time()
            if ahora - ultimo > 2 * INTERVALO_HB:
                # El proceso estuvo detenido: no se culpa a las demás por los
                # latidos que esta célula no pudo leer.
                self.tabla.gracia()
                ultimo = ahora
                continue
            ultimo = ahora
            for perdida, genes in self.tabla.revisar():
                for servicio in genes:
                    vivas, requeridas = self.tabla.disponibilidad(servicio)
                    vivas += servicio in self.genes
                    requeridas += servicio in self.genes
                    self._log(f"FALLA detectada: {perdida} dejó de latir. {servicio} disponibilidad "
                              f"{vivas}/{requeridas} -> se requiere clonar")
            self._recuperar()

    def _recuperar(self):
        ahora = time.time()
        vivas = sorted(self.tabla.vivas() + [self.cell_id])
        for perdida, e in self.tabla.copia().items():
            if e["estado"] != "perdida":
                continue
            if e["recuperando_por"] and ahora - e["recup_ts"] < ESPERA_CLON:
                continue  # alguien ya la está clonando
            if e["intentos"] >= MAX_INTENTOS_CLON:
                continue  # límite de intentos: no se clona indefinidamente
            # Responsable elegido de forma determinista: todas las células
            # calculan lo mismo con su tabla, sin controlador central.
            responsable = vivas[zlib.crc32(perdida.encode()) % len(vivas)]
            if responsable != self.cell_id:
                continue
            self.tabla.marcar_recuperacion(perdida, self.cell_id)
            archivos = list(e["genes"].values())
            self._log(f"Responsable de recuperar a {perdida}: clonando célula con genes {archivos} "
                      f"(intento {e['intentos'] + 1}/{MAX_INTENTOS_CLON})")
            self._enviar(mensaje("CLON", self.cell_id, perdida=perdida, genes=archivos))
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "--nodo", self.nodo_dir,
                              "--genes", *archivos, "--reemplaza", perdida],
                             start_new_session=True)


def main():
    parser = argparse.ArgumentParser(description="Célula servidor de la calculadora")
    parser.add_argument("--nodo", required=True, help="Dirección host:puerto del nodo")
    parser.add_argument("--genes", nargs="*", default=[],
                        help="Microservicios a cargar al iniciar (opcional), ej. SUM_v1.py")
    parser.add_argument("--reemplaza", help=argparse.SUPPRESS)  # lo usa la autorrecuperación
    args = parser.parse_args()

    celula = Celula(args.nodo, args.reemplaza)
    for archivo in args.genes:
        try:
            celula._log(celula.alta(archivo))
        except Exception as exc:  # noqa: BLE001
            celula._log(f"No se pudo cargar {archivo}: {exc}")
    celula.ejecutar()


if __name__ == "__main__":
    main()
