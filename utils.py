import re
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Callable, List


# Ecuador continental no aplica horario de verano: UTC-5 todo el año.
ZONA_ECUADOR = timezone(timedelta(hours=-5))


# Funciones utilitarias

def normalizar_texto(texto: str) -> str:
    """Normaliza texto para búsquedas"""
    if not texto:
        return ""
    texto = texto.lower().strip()
    texto = re.sub(r'[^\w\s]', '', texto)
    return texto


def calcular_match(candidato_habilidades: List[str], requisitos: List[str]) -> float:
    """Calcula porcentaje de match entre habilidades del candidato y requisitos"""
    if not requisitos:
        return 0.0

    candidato_set = set(normalizar_texto(h) for h in candidato_habilidades)
    requisitos_set = set(normalizar_texto(r) for r in requisitos)

    if not candidato_set:
        return 0.0

    matches = candidato_set.intersection(requisitos_set)
    return (len(matches) / len(requisitos_set)) * 100


def formatear_fecha(fecha: datetime) -> str:
    """Formatea fecha de manera amigable"""
    if not fecha:
        return "N/A"

    # PostgreSQL devuelve TIMESTAMPTZ con zona (aware) y `datetime.now()` es
    # naive: restarlos lanzaba TypeError y rompía las pantallas de detalle.
    if isinstance(fecha, datetime):
        if fecha.tzinfo is not None:
            fecha = fecha.astimezone().replace(tzinfo=None)
    else:
        fecha = datetime(fecha.year, fecha.month, fecha.day)

    hoy = datetime.now()
    diff = hoy - fecha

    if diff.days == 0:
        return "Hoy"
    elif diff.days == 1:
        return "Ayer"
    elif diff.days < 7:
        return f"Hace {diff.days} días"
    elif diff.days < 30:
        semanas = diff.days // 7
        return f"Hace {semanas} semana{'s' if semanas > 1 else ''}"
    else:
        return fecha.strftime("%d/%m/%Y")


def formatear_fecha_ec(fecha) -> str:
    """Fecha en hora de Ecuador (UTC-5) con formato dd/mm/aaaa.

    PostgreSQL devuelve TIMESTAMPTZ con zona: se convierte antes de formatear
    para que el candidato no vea la hora UTC ni un formato ISO crudo.
    """
    if not fecha:
        return "N/A"
    if isinstance(fecha, datetime) and fecha.tzinfo is not None:
        fecha = fecha.astimezone(ZONA_ECUADOR)
    return fecha.strftime("%d/%m/%Y")


def validar_email(email: str) -> bool:
    """Validación robusta de email"""
    patron = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    return re.match(patron, email) is not None


def generar_slug(texto: str) -> str:
    """Genera slug URL-friendly"""
    texto = normalizar_texto(texto)
    texto = re.sub(r'\s+', '-', texto)
    return texto[:50]


# Decoradores

def timer(func: Callable) -> Callable:
    """Mide tiempo de ejecución"""
    @wraps(func)
    def wrapper(*args, **kwargs):
        inicio = datetime.now()
        resultado = func(*args, **kwargs)
        fin = datetime.now()
        print(f"⏱️ {func.__name__} tomó {(fin - inicio).total_seconds():.4f}s")
        return resultado
    return wrapper


def memoize(func: Callable) -> Callable:
    """Cache simple para funciones puras"""
    cache = {}

    @wraps(func)
    def wrapper(*args):
        if args not in cache:
            cache[args] = func(*args)
        return cache[args]
    return wrapper
