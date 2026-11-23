"""
Carga dinámica de microservicios (genes activos).

Un microservicio es un archivo .py en la carpeta `microservicios/` que
declara:

    SERVICIO = "SUM"          # prefijo del Código de Contenido que atiende
    VERSION  = "1.0"
    def ejecutar(a, b): ...   # la funcionalidad

El programa base de la célula servidor no contiene ninguna operación: la
obtiene de aquí en tiempo de ejecución.

    localizar -> el archivo debe existir dentro de `microservicios/`
    validar   -> el módulo debe declarar SERVICIO, VERSION y ejecutar()
    cargar    -> se lee del disco y se ejecuta en memoria (importlib)
    activar   -> la célula lo guarda en su tabla de genes activos
    descargar -> la célula lo quita de su tabla; el módulo no se registra en
                 sys.modules, así que deja de existir en memoria
"""

import importlib.util
import os

DIR_MICROSERVICIOS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "microservicios")


class Gen:
    def __init__(self, archivo: str, servicio: str, version: str, ejecutar):
        self.archivo = archivo
        self.servicio = servicio
        self.version = version
        self.ejecutar = ejecutar

    def __str__(self):
        return f"{self.servicio} v{self.version} ({self.archivo})"


def listar() -> list:
    """Microservicios que existen en disco."""
    if not os.path.isdir(DIR_MICROSERVICIOS):
        return []
    return sorted(f for f in os.listdir(DIR_MICROSERVICIOS)
                  if f.endswith(".py") and not f.startswith("_"))


def localizar(archivo: str) -> str:
    if os.path.basename(archivo) != archivo or not archivo.endswith(".py"):
        raise ValueError(f"nombre de microservicio inválido: {archivo}")
    ruta = os.path.join(DIR_MICROSERVICIOS, archivo)
    if not os.path.isfile(ruta):
        raise FileNotFoundError(f"no existe el microservicio {archivo} en {DIR_MICROSERVICIOS}")
    return ruta


def cargar(archivo: str) -> Gen:
    """Localiza, carga en memoria y valida un microservicio. Lanza excepción si no es válido."""
    ruta = localizar(archivo)
    spec = importlib.util.spec_from_file_location(f"gen_{archivo[:-3]}", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)

    servicio = getattr(modulo, "SERVICIO", None)
    version = getattr(modulo, "VERSION", None)
    ejecutar = getattr(modulo, "ejecutar", None)
    if not isinstance(servicio, str) or not servicio.isalnum():
        raise ValueError(f"{archivo}: falta SERVICIO o no es válido")
    if not isinstance(version, str):
        raise ValueError(f"{archivo}: falta VERSION")
    if not callable(ejecutar):
        raise ValueError(f"{archivo}: falta la función ejecutar(a, b)")
    return Gen(archivo, servicio.upper(), version, ejecutar)
