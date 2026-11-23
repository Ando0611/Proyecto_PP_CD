"""
Tabla de células construida a partir de los latidos (HB) que viajan por
broadcast. Cada célula servidor, cada GUI y el Gestor de Servicios tienen su
PROPIA copia; no hay un registro central.

Estado de cada célula conocida:
    viva     -> llegó un latido hace menos de TIMEOUT_FALLA segundos
    perdida  -> dejó de latir teniendo genes activos (capacidad perdida)

Disponibilidad de un servicio S:
    vivas(S)      = células vivas con el gen S activo
    requeridas(S) = vivas(S) + perdidas(S)

Una célula perdida deja de contar en requeridas(S) cuando aparece un clon que
la reemplaza (su latido trae "reemplaza": <id de la perdida>). Una baja hecha
por el Gestor quita el gen ANTES de que la célula falle, por eso no genera
capacidad perdida.
"""

import threading
import time

from common.protocol import TIMEOUT_FALLA


class TablaCelulas:
    def __init__(self, propio_id: str = None):
        self.propio_id = propio_id
        self.lock = threading.Lock()
        # id -> {"nodo", "genes": {servicio: archivo}, "versiones", "pid", "ts",
        #        "estado", "recuperando_por", "recup_ts", "intentos"}
        self.celulas: dict = {}
        # células que ya fueron reemplazadas por un clon: si vuelven a latir
        # (p. ej. estaban suspendidas) se ignoran para no contarlas dos veces
        self.reemplazadas: set = set()

    def actualizar(self, hb: dict):
        """Procesa un latido. Regresa el id de la célula perdida que este latido
        reemplaza (si la tabla la tenía), para poder registrarlo."""
        with self.lock:
            if hb["origen"] in self.reemplazadas:
                return None
            entrada = self.celulas.setdefault(hb["origen"], {"intentos": 0, "recuperando_por": None})
            entrada.update(nodo=hb.get("nodo"), genes=hb.get("genes", {}),
                           versiones=hb.get("versiones", {}), pid=hb.get("pid"),
                           reemplaza=hb.get("reemplaza"), ts=time.time(), estado="viva")
            reemplazada = hb.get("reemplaza")
            if reemplazada:
                self.reemplazadas.add(reemplazada)
            if reemplazada and reemplazada in self.celulas:
                del self.celulas[reemplazada]
                return reemplazada
        return None

    def revisar(self) -> list:
        """Marca como perdidas las células que dejaron de latir.
        Regresa [(id, genes)] de las que se acaban de perder."""
        ahora = time.time()
        perdidas = []
        with self.lock:
            for cid, e in list(self.celulas.items()):
                if e["estado"] == "viva" and ahora - e["ts"] > TIMEOUT_FALLA:
                    if e["genes"]:
                        e["estado"] = "perdida"
                        perdidas.append((cid, dict(e["genes"])))
                    else:
                        del self.celulas[cid]  # sin genes: no hay capacidad que recuperar
        return perdidas

    def gracia(self):
        """Renueva la marca de tiempo de las células vivas. Se usa cuando el
        propio proceso estuvo detenido y no pudo leer latidos."""
        ahora = time.time()
        with self.lock:
            for e in self.celulas.values():
                if e["estado"] == "viva":
                    e["ts"] = ahora

    def marcar_recuperacion(self, perdida: str, responsable: str):
        with self.lock:
            e = self.celulas.get(perdida)
            if e and e["estado"] == "perdida":
                e["recuperando_por"] = responsable
                e["recup_ts"] = time.time()
                e["intentos"] += 1

    def vivas(self, servicio: str = None) -> list:
        with self.lock:
            return sorted(c for c, e in self.celulas.items()
                          if e["estado"] == "viva" and (servicio is None or servicio in e["genes"]))

    def esperadas(self, servicio: str) -> list:
        """Células de las que se espera ACK para el servicio (vivas y perdidas)."""
        with self.lock:
            return sorted(c for c, e in self.celulas.items() if servicio in e["genes"])

    def disponibilidad(self, servicio: str):
        with self.lock:
            vivas = sum(1 for e in self.celulas.values()
                        if e["estado"] == "viva" and servicio in e["genes"])
            requeridas = sum(1 for e in self.celulas.values() if servicio in e["genes"])
        return vivas, requeridas

    def servicios(self) -> list:
        with self.lock:
            return sorted({s for e in self.celulas.values() for s in e["genes"]})

    def copia(self) -> dict:
        with self.lock:
            return {c: dict(e) for c, e in self.celulas.items()}
