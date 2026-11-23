"""
Protocolo de mensajes de la Calculadora Distribuida (arquitectura ADS).

Todas las conexiones son sockets TCP. Cada mensaje es un objeto JSON en una
sola línea, terminado con '\n'.

Mensaje de conexión (lo primero que se envía al conectarse a un nodo):
    {"tipo": "conexion", "entidad": "nodo" | "gui" | "servidor" | "gestor", "id": "N1"}
El nodo contesta:
    {"tipo": "conexion_ok", "entidad": "nodo", "id": "N2"}

Todos los demás mensajes viajan por broadcast y llevan como mínimo:
    "id"      identificador único del mensaje (prevención de ciclos)
    "codigo"  Código de Contenido (las células deciden con él qué atender)
    "origen"  célula o nodo que generó el mensaje
    "huella"  lista con la trayectoria lógica: quién lo generó y por qué
              nodos/células ha pasado

Códigos de Contenido:
    <S>_REQ    solicitud de operación (S = SUM, SUB, MUL, DIV, ...)  inicio del evento
    ACK        una célula con el gen activo confirma que puede atender
    EVT_CONF   la GUI confirma el evento (Min. # de ACK alcanzado) y
               asigna una célula ejecutora
    <S>_RES    respuesta de la célula ejecutora                     procesamiento
    EVT_FIN    la GUI da por terminado el evento                    finalización
    HB         latido de una célula servidor (genes activos)
    HB_NODO    latido de un nodo (conexiones activas)
    CLON       una célula anuncia que va a clonar a una célula perdida
    SVC_ALTA / SVC_BAJA / SVC_MOD   órdenes del Gestor de Servicios
    SVC_RES    respuesta de una célula a una orden del Gestor
"""

import json
import uuid

# operación de la GUI -> servicio (prefijo del Código de Contenido)
SERVICIOS = {"+": "SUM", "-": "SUB", "*": "MUL", "/": "DIV"}

# ---------------------------------------------------------------------- #
# Parámetros de los protocolos del tercer parcial (en segundos)
# ---------------------------------------------------------------------- #
MIN_ACK = 2               # Min. # de ACK por omisión para aceptar un evento
VENTANA_ACK = 1.0         # tiempo que la GUI espera ACK
TIMEOUT_PROCESO = 3.0     # tiempo que la GUI espera la respuesta del ejecutor
INTERVALO_HB = 1.0        # cada cuánto late una célula / nodo
TIMEOUT_FALLA = 3.0       # sin latido durante este tiempo -> célula perdida
ESPERA_CLON = 8.0         # tiempo para que aparezca un clon antes de reintentar
MAX_INTENTOS_CLON = 3     # intentos de clonación por cada célula perdida


def nuevo_id() -> str:
    return str(uuid.uuid4())


def mensaje(codigo: str, origen: str, **campos) -> dict:
    """Mensaje genérico de broadcast con id, Código de Contenido, origen y huella."""
    msg = {"id": nuevo_id(), "codigo": codigo, "origen": origen, "huella": [origen]}
    msg.update(campos)
    return msg


def make_conexion(entidad: str, entidad_id: str, tipo: str = "conexion") -> dict:
    return {"tipo": tipo, "entidad": entidad, "id": entidad_id}


def make_solicitud(origen: str, folio: str, op: str, a: float, b: float) -> dict:
    return mensaje(SERVICIOS[op] + "_REQ", origen, folio=folio, a=a, b=b)


def servicio_de(codigo: str) -> str:
    """'SUM_REQ' -> 'SUM'."""
    return codigo.rsplit("_", 1)[0]


def texto_huella(huella) -> str:
    return " -> ".join(huella)


def enviar(sock, msg: dict) -> None:
    sock.sendall((json.dumps(msg) + "\n").encode("utf-8"))


def recibir(sock):
    """Generador que produce los mensajes JSON que van llegando por el socket."""
    for linea in sock.makefile("r", encoding="utf-8"):
        yield json.loads(linea)


def parse_direccion(texto: str):
    """Convierte 'host:puerto' en (host, puerto)."""
    host, puerto = texto.split(":")
    return host, int(puerto)
