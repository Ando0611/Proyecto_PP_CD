"""Microservicio (gen) de división. Se carga desde disco en tiempo de ejecución."""

SERVICIO = "DIV"
VERSION = "1.0"


def ejecutar(a, b):
    if b == 0:
        return "Error: división entre cero"
    return a / b
