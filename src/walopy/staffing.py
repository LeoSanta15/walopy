"""Dotación de centros de contacto con demanda que varía en el día: evaluación por intervalo, dotación, turnos y simulación.

La demanda llega como tasas por intervalo (una lista, o una matriz con una columna por clase) o como una función del tiempo. Cada intervalo se evalúa con
Erlang A como si fuera estacionario (el enfoque SIPP: «stationary independent period-by-period»), se dota por intervalo o para el día completo, se cubre esa
dotación con turnos mediante un programa entero (``scipy.optimize.milp``) y se comprueba con una simulación que sí arrastra la cola de un intervalo al siguiente.
"""
from __future__ import annotations

import collections
import heapq
import math
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from ._i18n import t as _t
from ._utils import as_fraction, as_int_positive, as_nonneg, as_positive, t_cuantil_975
from .advanced import (
    _EXPONENCIAL,
    MAX_CLASES,
    MAX_CLIENTES_TOTAL,
    MAX_REPLICAS,
    _distribuciones,
    _indicadores_erlang_a,
    _muestrear,
    _objetivos_por_clase,
    _por_clase,
    _texto_distribuciones,
    erlang_a_classes,
    erlang_a_classes_servers,
    erlang_a_classes_service_level,
    erlang_a_servers,
    erlang_a_service_level,
)

MAX_INTERVALOS = 10_000          # intervalos de un día (con 1 minuto por intervalo, un día tiene 1 440)
SUBPUNTOS_FUNCION = 9            # puntos medios con los que se promedia una función de t dentro de cada intervalo
FRACCION_INICIAL_DIARIO = 0.5    # la dotación diaria arranca en esta fracción de la carga ofrecida (la poda corrige el exceso)
_NAN = float("nan")


# ---------------------------------------------------------------------------
# Entradas: demanda, dotación por intervalo, objetivos
# ---------------------------------------------------------------------------

def _demanda(lam: object, interval: float, n_intervals: int | None) -> tuple[np.ndarray, float]:
    """Tasas por intervalo y clase (matriz n × K) y la duración del intervalo.

    ``lam`` es una lista (una clase), una lista de listas (una fila por intervalo, una columna por clase) o una función de t que devuelve un número o una
    secuencia con una tasa por clase; con una función hay que indicar ``n_intervals`` y la tasa de cada intervalo es el promedio de la función en él.
    """
    h = as_positive(interval, "interval")
    if callable(lam):
        if n_intervals is None:
            raise ValueError(_t("staffing.error.demanda.funcion_requiere_n"))
        n = as_int_positive(n_intervals, "n_intervals", max=MAX_INTERVALOS)
        filas = []
        for i in range(n):
            puntos = [lam(i * h + (j + 0.5) * h / SUBPUNTOS_FUNCION) for j in range(SUBPUNTOS_FUNCION)]
            valores = [np.atleast_1d(np.asarray(p, dtype=float)) for p in puntos]
            if any(v.shape != valores[0].shape or v.ndim != 1 for v in valores):
                raise ValueError(_t("staffing.error.demanda.funcion_forma"))
            filas.append(np.mean(valores, axis=0))
        tasas = np.array(filas, dtype=float)
    else:
        if isinstance(lam, (str, bytes, dict)) or not hasattr(lam, "__len__"):
            raise TypeError(_t("staffing.error.demanda.tipo", tipo=type(lam).__name__))
        try:
            tasas = np.asarray(lam)
        except (ValueError, TypeError):
            raise TypeError(_t("staffing.error.demanda.tipo", tipo=type(lam).__name__)) from None
        if tasas.dtype.kind not in "iuf":
            raise TypeError(_t("staffing.error.demanda.tipo", tipo=type(lam).__name__))
        tasas = tasas.astype(float)
        if tasas.ndim == 1:
            tasas = tasas[:, None]
        if tasas.ndim != 2 or tasas.shape[0] == 0 or tasas.shape[1] == 0:
            raise ValueError(_t("staffing.error.demanda.forma"))
        if tasas.shape[0] > MAX_INTERVALOS:
            raise ValueError(_t("staffing.error.demanda.demasiados_intervalos", max=MAX_INTERVALOS, n=tasas.shape[0]))
        if n_intervals is not None and as_int_positive(n_intervals, "n_intervals") != tasas.shape[0]:
            raise ValueError(_t("staffing.error.demanda.n_no_coincide", n=n_intervals, n_dado=tasas.shape[0]))
    if tasas.shape[1] > MAX_CLASES:
        raise ValueError(_t("advanced.error.erlang_a_clases.demasiadas_clases", max=MAX_CLASES, n=tasas.shape[1]))
    if not np.all(np.isfinite(tasas)) or np.any(tasas < 0.0):
        raise ValueError(_t("staffing.error.demanda.negativa"))
    if not np.any(tasas > 0.0):
        raise ValueError(_t("staffing.error.demanda.sin_llegadas"))
    return tasas, h


def _enteros_por_intervalo(valor: object, nombre: str, n: int, *, minimo: int = 0) -> list[int]:
    """Un entero ≥ ``minimo`` por intervalo: un número se repite en todos; una secuencia debe tener uno por intervalo."""
    def uno(x: object, etiqueta: str) -> int:
        if isinstance(x, (bool, np.bool_)) or not isinstance(x, (int, np.integer)):
            raise TypeError(_t("staffing.error.entero_tipo", nombre=etiqueta, tipo=type(x).__name__))
        if int(x) < minimo:
            raise ValueError(_t("staffing.error.entero_minimo", nombre=etiqueta, minimo=minimo, valor=int(x)))
        return int(x)
    if isinstance(valor, (int, np.integer)) and not isinstance(valor, (bool, np.bool_)):
        return [uno(valor, nombre)] * n
    if isinstance(valor, (str, bytes, dict)) or not hasattr(valor, "__len__"):
        raise TypeError(_t("staffing.error.entero_tipo", nombre=nombre, tipo=type(valor).__name__))
    elementos = list(valor)  # type: ignore[call-overload]
    if len(elementos) != n:
        raise ValueError(_t("staffing.error.una_por_intervalo", nombre=nombre, n=n, n_dado=len(elementos)))
    return [uno(x, f"{nombre}[{i}]") for i, x in enumerate(elementos)]


def _validar_objetivos(k_clases: int, max_abandon: object, max_wait_prob: object, min_service_level: object, t: object
                       ) -> tuple[list[float | None], list[float | None], float | None, float | None]:
    """Objetivos de servicio: abandono y nivel por clase, P(esperar) del sistema y el tiempo de espera ``t`` (``None`` si no se usa)."""
    max_ab = _objetivos_por_clase(max_abandon, "max_abandon", k_clases)  # type: ignore[arg-type]
    min_sl = _objetivos_por_clase(min_service_level, "min_service_level", k_clases)  # type: ignore[arg-type]
    pw_max = None
    if max_wait_prob is not None:
        nombre_pw = "max_wait_prob"
        pw_max = as_fraction(max_wait_prob, nombre_pw)  # type: ignore[arg-type]
        if not 0.0 < pw_max < 1.0:
            raise ValueError(_t("advanced.error.erlang_a_servers.objetivo_entre_0_1", nombre=nombre_pw))
    hay_nivel = any(x is not None for x in min_sl)
    if all(x is None for x in max_ab) and not hay_nivel and pw_max is None:
        raise ValueError(_t("advanced.error.erlang_a_servers.sin_objetivo"))
    espera = None
    if hay_nivel:
        if t is None:
            raise ValueError(_t("advanced.error.erlang_a_servers.nivel_servicio_requiere_t"))
        espera = as_nonneg(t, "t")  # type: ignore[arg-type]
    elif t is not None:
        espera = as_nonneg(t, "t")  # type: ignore[arg-type]
    return max_ab, min_sl, pw_max, espera


def _metodo(method: object) -> str:
    if method not in ("auto", "exact", "simulation"):
        raise ValueError(_t("advanced.error.erlang_a_classes_servers.metodo_invalido"))
    return str(method)


# ---------------------------------------------------------------------------
# Evaluación estacionaria de un intervalo (con memoria)
# ---------------------------------------------------------------------------

class _Estacionario:
    """Indicadores de un intervalo tratado como estacionario: P(abandono) y nivel de servicio por clase y P(esperar) del sistema."""

    def __init__(self, mus: Sequence[float], ths: Sequence[float], t: float | None, metodo: str, n_customers: int, n_replications: int, seed: int | None) -> None:
        self.mus, self.ths, self.t, self.metodo = list(mus), list(ths), t, metodo
        self.n_customers, self.n_replications, self.seed = n_customers, n_replications, seed
        self.cache: dict[tuple[tuple[float, ...], int], dict] = {}

    def __call__(self, lams: tuple[float, ...], c: int) -> dict:
        clave = (lams, c)
        if clave not in self.cache:
            self.cache[clave] = self._calcular(lams, c)
        return self.cache[clave]

    def _calcular(self, lams: tuple[float, ...], c: int) -> dict:
        k_total = len(lams)
        pab = [_NAN] * k_total
        sl: list[float] | None = None if self.t is None else [_NAN] * k_total
        activos = [k for k in range(k_total) if lams[k] > 0.0]
        if not activos:
            return {"pab": pab, "sl": sl, "pw": _NAN, "metodo": "exact"}
        if c == 0:
            for k in activos:
                pab[k] = 1.0
                if sl is not None:
                    sl[k] = 0.0
            return {"pab": pab, "sl": sl, "pw": 1.0, "metodo": "exact"}
        la = [lams[k] for k in activos]
        ma = [self.mus[k] for k in activos]
        ta = [self.ths[k] for k in activos]
        usado, pw = "exact", _NAN
        if len(activos) == 1 and self.metodo != "simulation":
            ind = _indicadores_erlang_a(la[0], ma[0], ta[0], c)
            pab[activos[0]], pw = ind["p_aband"], ind["p_espera"]
            if sl is not None and self.t is not None:
                sl[activos[0]] = erlang_a_service_level(la[0], ma[0], ta[0], c, self.t)
            return {"pab": pab, "sl": sl, "pw": pw, "metodo": usado}
        hecho = False
        if len(activos) >= 2 and self.metodo != "simulation":
            try:
                r = erlang_a_classes(la, ma, ta, c)
                niveles = list(erlang_a_classes_service_level(la, ma, ta, c, t=self.t)) if self.t is not None else None
                for j, k in enumerate(activos):
                    pab[k] = r.classes[j]["p_abandon"]
                    if sl is not None and niveles is not None:
                        sl[k] = niveles[j]
                pw, hecho = r.p_wait, True
            except ValueError:
                if self.metodo == "exact":
                    raise
        if not hecho:
            from .advanced import monte_carlo_erlang_a
            r2 = monte_carlo_erlang_a(la, ma, ta, c, n_customers=self.n_customers, n_replications=self.n_replications, t=self.t, seed=self.seed)
            for j, k in enumerate(activos):
                pab[k] = r2.classes[j]["p_abandon"]
                if sl is not None:
                    sl[k] = r2.classes[j]["service_level"]
            pw, usado = r2.p_wait, "simulation"
        return {"pab": pab, "sl": sl, "pw": pw, "metodo": usado}


def _ponderado(valores: Sequence[float], pesos: Sequence[float]) -> float:
    """Media ponderada que ignora los intervalos sin llegadas (peso 0 con valor NaN)."""
    num = sum(v * w for v, w in zip(valores, pesos) if w > 0.0)
    den = sum(w for w in pesos if w > 0.0)
    return num / den if den > 0.0 else _NAN


def _agregar(tasas: np.ndarray, h: float, filas: Sequence[dict], servidores: Sequence[int], con_nivel: bool) -> dict:
    """Indicadores del día: promedios de los de cada intervalo ponderados por las llegadas (por clase y en total)."""
    n, k_clases = tasas.shape
    llegadas = tasas * h
    por_clase = []
    for k in range(k_clases):
        w = llegadas[:, k].tolist()
        por_clase.append({
            "class_id": k, "arrivals": float(llegadas[:, k].sum()),
            "p_abandon": _ponderado([f["p_abandon"][k] for f in filas], w),
            "service_level": _ponderado([f["service_level"][k] for f in filas], w) if con_nivel else None,
        })
    w_total = llegadas.sum(axis=1).tolist()
    tot_ab = [sum(f["p_abandon"][k] * llegadas[i, k] for k in range(k_clases) if llegadas[i, k] > 0.0) for i, f in enumerate(filas)]
    p_ab = float(sum(tot_ab) / sum(w_total))
    nivel = None
    if con_nivel:
        tot_sl = [sum(f["service_level"][k] * llegadas[i, k] for k in range(k_clases) if llegadas[i, k] > 0.0) for i, f in enumerate(filas)]
        nivel = float(sum(tot_sl) / sum(w_total))
    return {
        "arrivals": float(sum(w_total)), "p_wait": _ponderado([f["p_wait"] for f in filas], w_total), "p_abandon": p_ab, "service_level": nivel,
        "classes": por_clase, "agent_intervals": int(sum(servidores)), "agent_time": float(sum(servidores)) * h,
    }


# ---------------------------------------------------------------------------
# Resultado de la evaluación por intervalo
# ---------------------------------------------------------------------------

@dataclass
class IntervalResult:
    """Indicadores de cada intervalo (tratado como estacionario) y del día, con los agentes dados por intervalo.

    Attributes
    ----------
    interval : float
        Duración de cada intervalo (en la misma unidad de tiempo que 1/μ y 1/θ).
    rates : numpy.ndarray
        Tasa de llegada por intervalo y clase (matriz n × K).
    servers : list[int]
        Agentes de cada intervalo.
    t : float or None
        Tiempo de espera del nivel de servicio.
    intervals : list[dict]
        Por intervalo: ``interval``, ``start``, ``end``, ``lam`` (por clase), ``servers``, ``load`` (Erlangs ofrecidos Σ λₖ/μₖ), ``p_wait``,
        ``p_abandon`` (por clase), ``service_level`` (por clase, con ``t``) y ``method`` (``'exact'`` o ``'simulation'``). Sin llegadas los indicadores son NaN.
    daily : dict
        Indicadores del día ponderados por las llegadas: ``arrivals``, ``p_wait``, ``p_abandon``, ``service_level``, ``classes`` (por clase),
        ``agent_intervals`` (Σ agentes) y ``agent_time`` (Σ agentes × duración).
    """

    interval: float
    rates: np.ndarray
    servers: list[int]
    t: float | None
    intervals: list[dict]
    daily: dict

    def to_frame(self) -> pd.DataFrame:
        """Una fila por intervalo; con varias clases, también la P(abandono) de cada una."""
        k_clases = self.rates.shape[1]
        filas = []
        for f in self.intervals:
            lam_total = float(sum(f["lam"]))
            llegadas = [x * self.interval for x in f["lam"]]
            fila = {
                _t("staffing.cabecera.to_frame.intervalo"): f["interval"], _t("staffing.cabecera.to_frame.inicio"): f["start"], _t("staffing.cabecera.to_frame.fin"): f["end"],
                "λ": lam_total, _t("staffing.cabecera.to_frame.agentes"): f["servers"], _t("staffing.cabecera.to_frame.carga"): f["load"],
                _t("staffing.cabecera.to_frame.p_esperar"): f["p_wait"],
                _t("advanced.cabecera.to_frame.p_abandono"): _ponderado(f["p_abandon"], llegadas),
            }
            if f["service_level"] is not None:
                fila[_t("advanced.cabecera.to_frame.nivel_servicio")] = _ponderado(f["service_level"], llegadas)
            if k_clases > 1:
                for k in range(k_clases):
                    fila[_t("staffing.cabecera.to_frame.p_abandono_clase", k=k)] = f["p_abandon"][k]
            filas.append(fila)
        return pd.DataFrame(filas)

    def summary(self) -> str:
        d = self.daily
        lineas = [_t("staffing.etiqueta.summary.evaluacion", n=len(self.intervals), h=self.interval, agentes=d["agent_intervals"], tiempo=d["agent_time"], llegadas=d["arrivals"])]
        texto = _t("staffing.etiqueta.summary.dia", p_wait=d["p_wait"], p_ab=d["p_abandon"])
        if d["service_level"] is not None:
            texto += _t("staffing.etiqueta.summary.dia_nivel", nivel=d["service_level"], t=self.t)
        lineas.append(texto)
        lineas.append(self.to_frame().to_string(index=False))
        return "\n".join(lineas)

    def __str__(self) -> str:
        return self.summary()


def _evaluar_intervalos(tasas: np.ndarray, h: float, servidores: Sequence[int], est: _Estacionario) -> IntervalResult:
    filas = []
    for i, (fila_tasas, c) in enumerate(zip(tasas, servidores)):
        lams = tuple(float(x) for x in fila_tasas)
        r = est(lams, c)
        carga = sum(x / m for x, m in zip(lams, est.mus))
        filas.append({
            "interval": i, "start": i * h, "end": (i + 1) * h, "lam": list(lams), "servers": int(c), "load": float(carga), "p_wait": r["pw"],
            "p_abandon": list(r["pab"]), "service_level": None if r["sl"] is None else list(r["sl"]), "method": r["metodo"],
        })
    return IntervalResult(interval=h, rates=tasas, servers=[int(c) for c in servidores], t=est.t, intervals=filas, daily=_agregar(tasas, h, filas, servidores, est.t is not None))


def erlang_a_intervals(
    lam: object,
    mu: float | Sequence[float],
    theta: float | Sequence[float],
    servers: int | Sequence[int],
    *,
    interval: float = 1.0,
    n_intervals: int | None = None,
    t: float | None = None,
    method: str = "auto",
    n_customers: int = 100_000,
    n_replications: int = 8,
    seed: int | None = 12345,
) -> IntervalResult:
    """Indicadores de cada intervalo del día con los agentes dados, tratando cada intervalo como estacionario (SIPP).

    Para cada intervalo se aplica Erlang A (``erlang_a`` con una clase, ``erlang_a_classes`` con varias) con la tasa de ese intervalo y sus agentes,
    como si el sistema hubiera llegado al equilibrio. Es rápido y exacto *para ese supuesto*; ignora que la cola de un intervalo pasa al siguiente
    (justo después de un pico el abandono real es mayor): para medir ese error, simula el día con ``monte_carlo_erlang_a_intervals``.

    Parameters
    ----------
    lam : sequence or callable
        Demanda: una lista con la tasa de llegadas de cada intervalo, una lista de listas (una fila por intervalo, una columna por clase, de mayor a menor
        prioridad, hasta 6) o una función de t que devuelve una tasa (o una por clase). Con una función hay que dar ``n_intervals``; la tasa de cada intervalo
        es el promedio de la función en él. Un intervalo sin llegadas no necesita agentes.
    mu, theta : float or sequence of float
        Tasas de servicio y de abandono (número común o uno por clase), en la unidad de tiempo de ``lam``.
    servers : int or sequence of int
        Agentes de cada intervalo (un entero para todos, o uno por intervalo; 0 es válido: todas las llegadas abandonan).
    interval : float
        Duración de cada intervalo en esa misma unidad de tiempo (por defecto 1).
    n_intervals : int, optional
        Número de intervalos (obligatorio si ``lam`` es una función).
    t : float, optional
        Si se indica, calcula también el nivel de servicio: fracción atendida esperando como máximo *t*.
    method : str
        ``'auto'`` (por defecto): modelo exacto donde llega y, si no (más de 3 clases, μ distintos con más de 2, o un intervalo demasiado grande), simulación
        estacionaria; ``'exact'`` o ``'simulation'`` para forzarlo.
    n_customers, n_replications, seed
        Tamaño, réplicas y semilla de la simulación estacionaria cuando se usa.

    Returns
    -------
    IntervalResult
        Indicadores por intervalo y del día (ponderados por las llegadas).

    Raises
    ------
    ValueError
        Si la demanda tiene tasas negativas o no finitas o ninguna llegada, si ``lam``, ``servers`` o ``n_intervals`` no cuadran, si hay más de 6 clases o 10 000 intervalos, o si ``method`` no es válido. También los de ``erlang_a_classes``.
    TypeError
        Si un argumento no es numérico o ``servers`` no son enteros.

    Examples
    --------
    >>> r = erlang_a_intervals([8.0, 12.0, 10.0], mu=1.0, theta=0.2, servers=[10, 14, 12])
    >>> [round(x["p_abandon"][0], 3) for x in r.intervals]
    [0.023, 0.024, 0.024]
    """
    tasas, h = _demanda(lam, interval, n_intervals)
    n, k_clases = tasas.shape
    mus, ths = _por_clase(mu, "mu", k_clases), _por_clase(theta, "theta", k_clases)
    c = _enteros_por_intervalo(servers, "servers", n)
    espera = None if t is None else as_nonneg(t, "t")
    est = _Estacionario(mus, ths, espera, _metodo(method), as_int_positive(n_customers, "n_customers"), as_int_positive(n_replications, "n_replications", max=MAX_REPLICAS), seed)
    return _evaluar_intervalos(tasas, h, c, est)


# ---------------------------------------------------------------------------
# Dotación por intervalo o para el día
# ---------------------------------------------------------------------------

@dataclass
class IntervalStaffingResult:
    """Dotación mínima por intervalo y sus indicadores.

    Attributes
    ----------
    servers : list[int]
        Agentes de cada intervalo.
    objective : str
        ``'interval'`` (cada intervalo cumple los objetivos) o ``'daily'`` (los cumple el día completo).
    evaluation : IntervalResult
        Indicadores de esa dotación (por intervalo y del día).
    targets : dict
        Los objetivos pedidos: ``max_abandon`` y ``min_service_level`` (por clase), ``max_wait_prob`` y ``t``.
    total_agent_intervals : int
        Suma de agentes de todos los intervalos (agentes × intervalo), a minimizar.
    """

    servers: list[int]
    objective: str
    evaluation: IntervalResult
    targets: dict
    total_agent_intervals: int

    def to_frame(self) -> pd.DataFrame:
        """La tabla de ``evaluation`` (una fila por intervalo)."""
        return self.evaluation.to_frame()

    def summary(self) -> str:
        cabecera = _t("staffing.etiqueta.summary.dotacion", objetivo=self.objective, total=self.total_agent_intervals, pico=max(self.servers))
        return cabecera + "\n" + self.evaluation.summary()

    def __str__(self) -> str:
        return self.summary()


def erlang_a_intervals_servers(
    lam: object,
    mu: float | Sequence[float],
    theta: float | Sequence[float],
    *,
    interval: float = 1.0,
    n_intervals: int | None = None,
    max_abandon: float | Sequence[float | None] | None = None,
    max_wait_prob: float | None = None,
    min_service_level: float | Sequence[float | None] | None = None,
    t: float | None = None,
    objective: str = "interval",
    min_servers: int | Sequence[int] = 0,
    c_max: int = 10_000,
    method: str = "auto",
    n_customers: int = 100_000,
    n_replications: int = 8,
    seed: int | None = 12345,
) -> IntervalStaffingResult:
    """Agentes mínimos de cada intervalo del día para cumplir los objetivos de servicio (cada intervalo estacionario, SIPP).

    Con ``objective='interval'`` (por defecto) cada intervalo cumple **por sí mismo** todos los objetivos: es lo que hace ``erlang_a_servers`` (una clase) o
    ``erlang_a_classes_servers`` (varias) con la tasa de ese intervalo. Con ``objective='daily'`` los objetivos se exigen al **día completo**: P(abandono) y nivel
    de servicio de cada clase ponderados por sus llegadas y P(esperar) ponderada por todas; así se puede compensar un intervalo flojo con otro holgado y se
    gastan menos agentes. Se resuelve por análisis marginal (se añade el agente que más reduce el incumplimiento diario y se podan los que sobran), óptimo
    cuando los indicadores son convexos en el número de agentes, lo habitual; el resultado es mínimo en el sentido de que no se puede quitar ningún agente.
    La dotación diaria con varias clases evalúa muchos tamaños con el modelo de ``erlang_a_classes`` (o simulación): es la opción lenta.

    Parameters
    ----------
    lam, mu, theta, interval, n_intervals
        Igual que en ``erlang_a_intervals``.
    max_abandon : float or sequence, optional
        Máxima probabilidad de abandono, en (0, 1): un número para todas las clases o una secuencia con uno por clase (``None`` donde no hay objetivo).
    max_wait_prob : float, optional
        Máxima probabilidad de que quien llega (de cualquier clase) tenga que esperar, en (0, 1).
    min_service_level : float or sequence, optional
        Mínimo nivel de servicio, en (0, 1), en el mismo formato que ``max_abandon``. Requiere ``t``.
    t : float, optional
        Tiempo de espera del nivel de servicio (≥ 0).
    objective : str
        ``'interval'`` (cada intervalo cumple) o ``'daily'`` (cumple el día completo).
    min_servers : int or sequence of int
        Mínimo de agentes por intervalo (un entero para todos o uno por intervalo; por defecto 0). Un intervalo sin llegadas queda en este mínimo.
    c_max : int
        Cota superior de agentes por intervalo (por defecto 10 000).
    method, n_customers, n_replications, seed
        Cómo se evalúa cada tamaño en los casos con varias clases: igual que en ``erlang_a_classes_servers``.

    Returns
    -------
    IntervalStaffingResult
        Agentes por intervalo, sus indicadores y la suma de agentes × intervalo.

    Raises
    ------
    ValueError
        Si no se indica ningún objetivo, si un objetivo está fuera de (0, 1) o no tiene uno por clase, si ``min_service_level`` se da sin ``t``, si ``objective`` o ``method`` no son válidos o si ni con ``c_max`` agentes se cumplen. También los de ``erlang_a_intervals``.
    TypeError
        Si un argumento no es numérico o una secuencia contiene valores que no lo son.

    Examples
    --------
    >>> r = erlang_a_intervals_servers([8.0, 12.0, 10.0], mu=1.0, theta=0.2, max_abandon=0.02)
    >>> r.servers
    [11, 15, 13]
    """
    tasas, h = _demanda(lam, interval, n_intervals)
    n, k_clases = tasas.shape
    mus, ths = _por_clase(mu, "mu", k_clases), _por_clase(theta, "theta", k_clases)
    if objective not in ("interval", "daily"):
        raise ValueError(_t("staffing.error.objetivo_invalido"))
    metodo = _metodo(method)
    c_max = as_int_positive(c_max, "c_max", max=10**6)
    minimos = _enteros_por_intervalo(min_servers, "min_servers", n)
    max_ab, min_sl, pw_max, espera = _validar_objetivos(k_clases, max_abandon, max_wait_prob, min_service_level, t)
    n_cust = as_int_positive(n_customers, "n_customers")
    n_rep = as_int_positive(n_replications, "n_replications", max=MAX_REPLICAS)
    est = _Estacionario(mus, ths, espera, metodo, n_cust, n_rep, seed)
    objetivos = {"max_abandon": max_ab, "min_service_level": min_sl, "max_wait_prob": pw_max, "t": espera}
    if objective == "interval":
        servidores = [_dotar_intervalo(tuple(float(x) for x in fila), mus, ths, max_ab, min_sl, pw_max, espera, c_max, metodo, n_cust, n_rep, seed, minimos[i])
                      for i, fila in enumerate(tasas)]
    else:
        servidores = _dotar_dia(tasas, h, minimos, max_ab, min_sl, pw_max, c_max, est)
    evaluacion = _evaluar_intervalos(tasas, h, servidores, est)
    return IntervalStaffingResult(servers=servidores, objective=objective, evaluation=evaluacion, targets=objetivos, total_agent_intervals=int(sum(servidores)))


def _dotar_intervalo(lams: tuple[float, ...], mus: Sequence[float], ths: Sequence[float], max_ab: Sequence[float | None], min_sl: Sequence[float | None],
                     pw_max: float | None, t: float | None, c_max: int, metodo: str, n_customers: int, n_replications: int, seed: int | None, minimo: int) -> int:
    """Mínimo de agentes de un intervalo (todos los objetivos a la vez) con ``erlang_a_servers`` o ``erlang_a_classes_servers``."""
    activos = [k for k, x in enumerate(lams) if x > 0.0]
    if not activos:
        return minimo
    ab = [max_ab[k] for k in activos]
    sl = [min_sl[k] for k in activos]
    if all(x is None for x in ab) and all(x is None for x in sl) and pw_max is None:
        return minimo                                    # sin objetivo para las clases que llegan: nada obliga a dotar
    if len(activos) == 1:
        k = activos[0]
        c = erlang_a_servers(lams[k], mus[k], ths[k], max_abandon=ab[0], max_wait_prob=pw_max, min_service_level=sl[0], t=t, c_max=c_max).servers
    else:
        c = erlang_a_classes_servers([lams[k] for k in activos], [mus[k] for k in activos], [ths[k] for k in activos], max_abandon=ab, max_wait_prob=pw_max,
                                     min_service_level=sl, t=t, method=metodo, c_max=c_max, n_customers=n_customers, n_replications=n_replications, seed=seed).servers
    return max(c, minimo)


def _metas(tasas: np.ndarray, h: float, max_ab: Sequence[float | None], min_sl: Sequence[float | None], pw_max: float | None) -> list[tuple[str, int | None, float, np.ndarray]]:
    """Objetivos del día como (tipo, clase, cota, llegadas por intervalo que lo ponderan): «ab» y «pw» deben quedar bajo la cota, «sl» sobre ella."""
    llegadas = tasas * h
    metas: list[tuple[str, int | None, float, np.ndarray]] = []
    for k in range(tasas.shape[1]):
        if max_ab[k] is not None and llegadas[:, k].sum() > 0.0:
            metas.append(("ab", k, float(max_ab[k]), llegadas[:, k]))   # type: ignore[arg-type]
        if min_sl[k] is not None and llegadas[:, k].sum() > 0.0:
            metas.append(("sl", k, float(min_sl[k]), llegadas[:, k]))   # type: ignore[arg-type]
    if pw_max is not None:
        metas.append(("pw", None, pw_max, llegadas.sum(axis=1)))
    return metas


def _dotar_dia(tasas: np.ndarray, h: float, minimos: Sequence[int], max_ab: Sequence[float | None], min_sl: Sequence[float | None], pw_max: float | None,
               c_max: int, est: _Estacionario) -> list[int]:
    """Dotación que cumple los objetivos del día completo con el menor número de agentes: análisis marginal y poda."""
    n, k_clases = tasas.shape
    total = (tasas * h).sum(axis=1)
    metas = _metas(tasas, h, max_ab, min_sl, pw_max)
    cargas = [sum(x / m for x, m in zip(fila, est.mus)) for fila in tasas]
    c = [max(minimos[i], math.ceil(FRACCION_INICIAL_DIARIO * cargas[i])) if total[i] > 0.0 else minimos[i] for i in range(n)]

    def valor(i: int, ci: int, meta: tuple[str, int | None, float, np.ndarray]) -> float:
        r = est(tuple(float(x) for x in tasas[i]), ci)
        tipo, k = meta[0], meta[1]
        if tipo == "pw":
            return float(r["pw"])
        if r["sl"] is None and tipo == "sl":
            raise ValueError(_t("advanced.error.erlang_a_servers.nivel_servicio_requiere_t"))
        return float(r["pab"][k] if tipo == "ab" else r["sl"][k])    # type: ignore[index]

    denominadores = [float(m[3].sum()) for m in metas]

    def incumplimiento(numeradores: Sequence[float]) -> float:
        v = 0.0
        for (tipo, _k, cota, _w), num, den in zip(metas, numeradores, denominadores):
            media = num / den
            v += max(0.0, (media - cota) / cota) if tipo != "sl" else max(0.0, (cota - media) / cota)
        return v

    def numeradores(c_actual: Sequence[int]) -> list[float]:
        return [sum(float(m[3][i]) * valor(i, c_actual[i], m) for i in range(n) if m[3][i] > 0.0) for m in metas]

    num = numeradores(c)
    viol = incumplimiento(num)
    while viol > 0.0:
        mejor, mejor_gan, mejor_num = -1, 0.0, None
        for i in range(n):
            if total[i] <= 0.0 or c[i] >= c_max:
                continue
            nuevo = list(num)
            for j, m in enumerate(metas):
                w = float(m[3][i])
                if w > 0.0:
                    nuevo[j] += w * (valor(i, c[i] + 1, m) - valor(i, c[i], m))
            ganancia = viol - incumplimiento(nuevo)
            if ganancia > mejor_gan:
                mejor, mejor_gan, mejor_num = i, ganancia, nuevo
        if mejor < 0 or mejor_num is None:
            raise ValueError(_t("advanced.error.erlang_a_servers.inalcanzable", c_max=c_max))
        c[mejor] += 1
        num, viol = mejor_num, incumplimiento(mejor_num)
    # Poda: quita agentes mientras se sigan cumpliendo los objetivos del día (parte de los intervalos más holgados).
    cambio = True
    while cambio:
        cambio = False
        for i in sorted(range(n), key=lambda x: -c[x]):
            if total[i] <= 0.0 or c[i] <= minimos[i]:
                continue
            nuevo = list(num)
            for j, m in enumerate(metas):
                w = float(m[3][i])
                if w > 0.0:
                    nuevo[j] += w * (valor(i, c[i] - 1, m) - valor(i, c[i], m))
            if incumplimiento(nuevo) <= 0.0:
                c[i] -= 1
                num, cambio = nuevo, True
    return c


# ---------------------------------------------------------------------------
# Cobertura con turnos: programa entero
# ---------------------------------------------------------------------------

MAX_TURNOS = 20_000              # turnos candidatos (variables del programa entero)


@dataclass
class ShiftPlanResult:
    """Plan de turnos que cubre los agentes requeridos de cada intervalo con el menor costo.

    Attributes
    ----------
    shifts : list[dict]
        Los turnos con al menos un agente: ``name``, ``start`` (intervalo de inicio), ``length``, ``breaks`` (intervalos de descanso, relativos al inicio),
        ``cost`` (por agente) y ``agents``.
    coverage : list[int]
        Agentes trabajando en cada intervalo.
    required : list[int]
        Los agentes requeridos de cada intervalo.
    surplus, shortfall : list[int]
        Por intervalo, los agentes de más y los que faltan (solo hay faltantes con ``shortfall_penalty``).
    total_agents : int
        Agentes (personas) del plan.
    total_cost : float
        Costo total (turnos y, si se pidió, penalización de faltantes).
    status : str
        ``'optimal'`` o ``'time_limit'`` (la mejor solución hallada en el tiempo dado).
    """

    shifts: list[dict]
    coverage: list[int]
    required: list[int]
    surplus: list[int]
    shortfall: list[int]
    total_agents: int
    total_cost: float
    status: str

    def to_frame(self) -> pd.DataFrame:
        """Una fila por turno usado."""
        filas = [{
            _t("staffing.cabecera.to_frame.turno"): s["name"], _t("staffing.cabecera.to_frame.inicio_turno"): s["start"], _t("staffing.cabecera.to_frame.duracion"): s["length"],
            _t("staffing.cabecera.to_frame.descansos"): ",".join(str(b) for b in s["breaks"]), _t("staffing.cabecera.to_frame.personas"): s["agents"],
            _t("staffing.cabecera.to_frame.costo"): s["cost"],
        } for s in self.shifts]
        return pd.DataFrame(filas)

    def coverage_frame(self) -> pd.DataFrame:
        """Una fila por intervalo: requeridos, cubiertos, sobrantes y faltantes."""
        return pd.DataFrame({
            _t("staffing.cabecera.to_frame.intervalo"): range(len(self.coverage)), _t("staffing.cabecera.to_frame.requeridos"): self.required,
            _t("staffing.cabecera.to_frame.cubiertos"): self.coverage, _t("staffing.cabecera.to_frame.sobrantes"): self.surplus, _t("staffing.cabecera.to_frame.faltantes"): self.shortfall,
        })

    def summary(self) -> str:
        cabecera = _t("staffing.etiqueta.summary.turnos", personas=self.total_agents, costo=self.total_cost, estado=self.status, sobrantes=sum(self.surplus), faltantes=sum(self.shortfall))
        return cabecera + "\n" + self.to_frame().to_string(index=False)

    def __str__(self) -> str:
        return self.summary()


def _entero_en(valor: object, nombre: str, minimo: int, maximo: int | None = None) -> int:
    if isinstance(valor, (bool, np.bool_)) or not isinstance(valor, (int, np.integer)):
        raise TypeError(_t("staffing.error.entero_tipo", nombre=nombre, tipo=type(valor).__name__))
    v = int(valor)
    if v < minimo or (maximo is not None and v > maximo):
        raise ValueError(_t("staffing.error.entero_minimo", nombre=nombre, minimo=minimo, valor=v))
    return v


def _lista_enteros(valor: object, nombre: str, minimo: int) -> list[int]:
    if isinstance(valor, (int, np.integer)) and not isinstance(valor, (bool, np.bool_)):
        return [_entero_en(valor, nombre, minimo)]
    if isinstance(valor, (str, bytes, dict)) or not hasattr(valor, "__iter__"):
        raise TypeError(_t("staffing.error.entero_tipo", nombre=nombre, tipo=type(valor).__name__))
    return [_entero_en(x, f"{nombre}[{i}]", minimo) for i, x in enumerate(valor)]  # type: ignore[attr-defined]


def _turno(inicio: int, largo: int, descansos: Sequence[int], n: int, ciclico: bool, nombre: str, costo: float, maximo: int | None) -> dict:
    """Un turno candidato: los intervalos que cubre (sin sus descansos) y su costo por agente."""
    if largo > n or (not ciclico and inicio + largo > n):
        raise ValueError(_t("staffing.error.turno_fuera", nombre=nombre, inicio=inicio, largo=largo, n=n))
    if any(b < 0 or b >= largo for b in descansos):
        raise ValueError(_t("staffing.error.descanso_fuera", nombre=nombre, largo=largo))
    ocupados = [(inicio + k) % n for k in range(largo) if k not in set(descansos)]
    return {"name": nombre, "start": inicio, "length": largo, "breaks": sorted(set(descansos)), "cover": ocupados, "cost": costo, "max": maximo}


def _candidatos(n: int, shifts: object, shift_length: object, starts: object, breaks: object, break_window: object, break_length: int, ciclico: bool,
                fixed_cost: float, cost_per_interval: float, paid_breaks: bool, max_per_shift: int | None) -> list[dict]:
    """Los turnos candidatos: los dados explícitamente y/o los generados con ``shift_length``, ``starts`` y los descansos."""
    def costo_de(largo: int, descansos: Sequence[int]) -> float:
        pagados = largo if paid_breaks else largo - len(set(descansos))
        return fixed_cost + cost_per_interval * pagados

    candidatos: list[dict] = []
    if shifts is not None:
        nombre_shifts = "shifts"
        if isinstance(shifts, (str, bytes, dict)) or not hasattr(shifts, "__iter__"):
            raise TypeError(_t("staffing.error.entero_tipo", nombre=nombre_shifts, tipo=type(shifts).__name__))
        for j, s in enumerate(shifts):  # type: ignore[attr-defined]
            if isinstance(s, dict):
                inicio, largo = _entero_en(s.get("start"), "start", 0, n - 1), _entero_en(s.get("length"), "length", 1)
                desc = _lista_enteros(s.get("breaks", []), "breaks", 0)
                costo = float(as_nonneg(s["cost"], "cost")) if "cost" in s else costo_de(largo, desc)
                maximo = _entero_en(s["max"], "max", 0) if "max" in s else max_per_shift
                nombre = str(s.get("name", _t("staffing.etiqueta.turno_defecto", j=j)))
            else:
                if isinstance(s, (str, bytes)) or not hasattr(s, "__len__") or len(s) != 2:
                    raise TypeError(_t("staffing.error.turno_tipo"))
                inicio, largo = _entero_en(s[0], "start", 0, n - 1), _entero_en(s[1], "length", 1)
                desc, costo, maximo, nombre = [], costo_de(largo, []), max_per_shift, _t("staffing.etiqueta.turno_defecto", j=j)
            candidatos.append(_turno(inicio, largo, desc, n, ciclico, nombre, costo, maximo))
    if shift_length is not None:
        largos = _lista_enteros(shift_length, "shift_length", 1)
        fijos = _lista_enteros(breaks if breaks is not None else [], "breaks", 0)
        ventana = None
        if break_window is not None:
            if isinstance(break_window, (str, bytes, dict)) or not hasattr(break_window, "__len__") or len(break_window) != 2:  # type: ignore[arg-type]
                raise TypeError(_t("staffing.error.ventana_tipo"))
            lo, hi = _entero_en(break_window[0], "break_window[0]", 0), _entero_en(break_window[1], "break_window[1]", 0)  # type: ignore[index]
            if hi < lo:
                raise ValueError(_t("staffing.error.ventana_orden"))
            ventana = (lo, hi)
        puntos = _lista_enteros(starts, "starts", 0) if starts is not None else None
        for largo in largos:
            inicios = puntos if puntos is not None else list(range(n if ciclico else max(0, n - largo + 1)))
            for inicio in inicios:
                if inicio >= n:
                    nombre_starts = "starts"
                    raise ValueError(_t("staffing.error.entero_minimo", nombre=nombre_starts, minimo=0, valor=inicio))
                variantes: list[list[int]] = [[]]
                if ventana is not None:
                    variantes = [[b + d for d in range(break_length)] for b in range(ventana[0], ventana[1] + 1) if b + break_length <= largo]
                    if not variantes:
                        continue
                for variante in variantes:
                    desc = sorted(set(fijos) | set(variante))
                    if any(b >= largo for b in desc):
                        continue
                    if not ciclico and inicio + largo > n:
                        continue
                    candidatos.append(_turno(inicio, largo, desc, n, ciclico, f"{inicio}+{largo}" + (f" ({','.join(map(str, desc))})" if desc else ""), costo_de(largo, desc), max_per_shift))
    if not candidatos:
        raise ValueError(_t("staffing.error.sin_turnos"))
    if len(candidatos) > MAX_TURNOS:
        raise ValueError(_t("staffing.error.demasiados_turnos", max=MAX_TURNOS, n=len(candidatos)))
    return candidatos


def _turnos_y_limites(n: int, shifts: object, shift_length: object, starts: object, breaks: object, break_window: object, break_length: object, cyclic: object,
                      fixed_cost: object, cost_per_interval: object, paid_breaks: object, max_per_shift: object, max_agents: object, time_limit: object
                      ) -> tuple[list[dict], int | None, float | None]:
    """Valida las opciones de turnos y devuelve los turnos candidatos, el máximo de personas y el límite de tiempo del solver."""
    for nombre_bool, valor_bool in (("cyclic", cyclic), ("paid_breaks", paid_breaks)):
        if not isinstance(valor_bool, (bool, np.bool_)):
            raise TypeError(_t("staffing.error.booleano", nombre=nombre_bool))
    b_len = _entero_en(break_length, "break_length", 1)
    f_cost, c_int = as_nonneg(fixed_cost, "fixed_cost"), as_nonneg(cost_per_interval, "cost_per_interval")  # type: ignore[arg-type]
    m_shift = None if max_per_shift is None else _entero_en(max_per_shift, "max_per_shift", 0)
    m_agents = None if max_agents is None else _entero_en(max_agents, "max_agents", 0)
    limite = None if time_limit is None else as_positive(time_limit, "time_limit")  # type: ignore[arg-type]
    cands = _candidatos(n, shifts, shift_length, starts, breaks, break_window, b_len, bool(cyclic), f_cost, c_int, bool(paid_breaks), m_shift)
    return cands, m_agents, limite


def _matriz_cobertura(cands: Sequence[dict], n: int) -> Any:
    """Matriz dispersa intervalos × turnos: 1 donde el turno cubre el intervalo."""
    from scipy.sparse import csr_matrix
    filas, columnas = [], []
    for j, cd in enumerate(cands):
        for i in cd["cover"]:
            filas.append(i)
            columnas.append(j)
    return csr_matrix((np.ones(len(filas)), (filas, columnas)), shape=(n, len(cands)))


def _resolver_milp(obj: np.ndarray, bloques: Sequence[tuple], integralidad: np.ndarray, ub: np.ndarray, personas: np.ndarray, limite: float | None) -> tuple[np.ndarray, str]:
    """Programa entero de costo mínimo; entre los planes de igual costo, el de menos personas. Devuelve la solución y su estado."""
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import csr_matrix, vstack

    def juntas(extra: Sequence[tuple]) -> list:
        """Todas las restricciones en una sola matriz (``scipy`` 1.9 falla al combinar tres bloques sueltos)."""
        todas = list(bloques) + list(extra)
        return [LinearConstraint(vstack([b[0] for b in todas], format="csr"), lb=np.concatenate([b[1] for b in todas]), ub=np.concatenate([b[2] for b in todas]))]

    opciones: dict = {"disp": False}
    if limite is not None:
        opciones["time_limit"] = limite
    limites = Bounds(np.zeros(len(obj)), ub)
    res = milp(obj, constraints=juntas([]), integrality=integralidad, bounds=limites, options=opciones)
    if res.x is not None and res.status == 0:
        # Desempate: entre los planes de menor costo, el de menos personas (así el resultado no depende del solver ni de su versión).
        tope_costo = float(res.fun) + 1e-5 + 1e-9 * abs(float(res.fun))
        con_tope = juntas([(csr_matrix(obj[None, :]), np.full(1, -np.inf), np.full(1, tope_costo))])
        res2 = milp(personas, constraints=con_tope, integrality=integralidad, bounds=limites, options=opciones)
        if res2.x is not None and res2.status == 0:
            res = res2
    if res.x is None:
        raise ValueError(_t("staffing.error.turnos_infactible" if res.status == 2 else "staffing.error.turnos_sin_solucion"))
    estado = "optimal" if res.status == 0 else "time_limit"
    if estado == "time_limit":
        warnings.warn(_t("staffing.aviso.limite_de_tiempo"), RuntimeWarning, stacklevel=3)
    return res.x, estado


def plan_shifts(
    required: object,
    *,
    shifts: object = None,
    shift_length: object = None,
    starts: object = None,
    breaks: object = None,
    break_window: object = None,
    break_length: int = 1,
    cyclic: bool = False,
    fixed_cost: float = 0.0,
    cost_per_interval: float = 1.0,
    paid_breaks: bool = False,
    max_per_shift: int | None = None,
    max_agents: int | None = None,
    shortfall_penalty: float | None = None,
    time_limit: float | None = None,
) -> ShiftPlanResult:
    """Cubre los agentes requeridos de cada intervalo con turnos, al menor costo (programa entero, ``scipy.optimize.milp``).

    Elige cuántas personas asignar a cada turno candidato para que, en todos los intervalos, las que están trabajando (sin contar sus descansos) sean al
    menos las requeridas; entre los planes de menor costo, elige el de menos personas. Todas las posiciones se miden en intervalos (con intervalos de 30 minutos, un turno de 8 horas dura 16). Los turnos candidatos se
    dan a mano con ``shifts`` y/o se generan con ``shift_length`` (una duración o varias), todos los inicios posibles (o los de ``starts``), descansos fijos
    (``breaks``) y un descanso flexible dentro de una ventana (``break_window``).

    Parameters
    ----------
    required : sequence of int or IntervalStaffingResult
        Agentes requeridos de cada intervalo (por ejemplo, ``erlang_a_intervals_servers(...).servers``), o directamente ese resultado.
    shifts : sequence, optional
        Turnos candidatos: cada uno es ``(inicio, duración)`` o un diccionario con ``start``, ``length`` y, si se quiere, ``breaks`` (intervalos de descanso
        relativos al inicio), ``cost`` (por persona), ``max`` (personas como máximo) y ``name``.
    shift_length : int or sequence of int, optional
        Genera turnos de esas duraciones que empiezan en cada intervalo donde caben (o en los de ``starts``).
    starts : sequence of int, optional
        Intervalos de inicio permitidos para los turnos generados (por defecto, todos).
    breaks : sequence of int, optional
        Descansos fijos de los turnos generados: intervalos relativos al inicio, en los que la persona no cubre.
    break_window : tuple of int, optional
        ``(primero, último)``: cada turno generado lleva además un descanso que puede empezar en cualquier intervalo relativo de esa ventana (se generan todas las variantes).
    break_length : int
        Duración en intervalos del descanso flexible (por defecto 1).
    cyclic : bool
        Si ``True``, el día es circular: un turno puede pasar de la última a la primera posición (turnos de noche que cruzan la medianoche).
    fixed_cost, cost_per_interval : float
        Costo de un turno generado: ``fixed_cost`` + ``cost_per_interval`` × intervalos pagados (todos menos los descansos, salvo ``paid_breaks=True``).
    paid_breaks : bool
        Si los descansos se pagan (por defecto no).
    max_per_shift : int, optional
        Máximo de personas por turno candidato.
    max_agents : int, optional
        Máximo de personas en total.
    shortfall_penalty : float, optional
        Si se indica, se permite no cubrir lo requerido con este costo por agente faltante en un intervalo; sin ella, la cobertura es obligatoria.
    time_limit : float, optional
        Segundos máximos del solver; si se agota se devuelve la mejor solución hallada con ``status='time_limit'``.

    Returns
    -------
    ShiftPlanResult
        Los turnos con sus personas, la cobertura por intervalo y el costo.

    Raises
    ------
    ValueError
        Si no hay turnos candidatos o alguno no cabe en el día, si un intervalo requerido no lo cubre ningún turno o el problema es inviable (por ejemplo, con ``max_agents``), o si algún argumento está fuera de su dominio.
    TypeError
        Si un argumento no es del tipo esperado.

    Examples
    --------
    >>> r = plan_shifts([2, 2, 4, 4, 4, 4, 2, 2], shift_length=4, starts=[0, 2, 4])
    >>> r.total_agents, r.total_cost
    (6, 24.0)
    """
    from scipy.sparse import csr_matrix

    if isinstance(required, IntervalStaffingResult):
        required = required.servers
    nombre_req = "required"
    if isinstance(required, (str, bytes, dict)) or not hasattr(required, "__len__") or len(required) == 0:  # type: ignore[arg-type]
        raise TypeError(_t("staffing.error.entero_tipo", nombre=nombre_req, tipo=type(required).__name__))
    req = _enteros_por_intervalo(required, nombre_req, len(required), minimo=0)  # type: ignore[arg-type]
    n = len(req)
    if n > MAX_INTERVALOS:
        raise ValueError(_t("staffing.error.demanda.demasiados_intervalos", max=MAX_INTERVALOS, n=n))
    cands, m_agents, limite = _turnos_y_limites(n, shifts, shift_length, starts, breaks, break_window, break_length, cyclic, fixed_cost, cost_per_interval, paid_breaks,
                                                max_per_shift, max_agents, time_limit)
    penalizacion = None if shortfall_penalty is None else as_positive(shortfall_penalty, "shortfall_penalty")
    s = len(cands)
    if max(req) == 0:
        return ShiftPlanResult(shifts=[], coverage=[0] * n, required=req, surplus=[0] * n, shortfall=[0] * n, total_agents=0, total_cost=0.0, status="optimal")
    cobertura = _matriz_cobertura(cands, n)
    sin_turno = [i for i in range(n) if req[i] > 0 and cobertura[i].nnz == 0]
    if sin_turno and penalizacion is None:
        raise ValueError(_t("staffing.error.intervalo_sin_turno", intervalo=sin_turno[0], requeridos=req[sin_turno[0]]))
    tope = max(req)
    ub = np.array([min(tope, cd["max"]) if cd["max"] is not None else tope for cd in cands], dtype=float)
    costos = np.array([cd["cost"] for cd in cands], dtype=float)
    n_var = s + (n if penalizacion is not None else 0)
    obj = np.concatenate([costos, np.full(n_var - s, penalizacion)]) if penalizacion is not None else costos
    A = cobertura
    if penalizacion is not None:
        from scipy.sparse import hstack, identity
        A = hstack([cobertura, identity(n, format="csr")], format="csr")
    bloques = [(A, np.array(req, dtype=float), np.full(n, np.inf))]
    if m_agents is not None:
        total_fila = np.concatenate([np.ones(s), np.zeros(n_var - s)])[None, :]
        bloques.append((csr_matrix(total_fila), np.zeros(1), np.full(1, float(m_agents))))

    integralidad = np.concatenate([np.ones(s), np.zeros(n_var - s)])
    ub_total = np.concatenate([ub, np.full(n_var - s, float(tope))])
    solucion, estado = _resolver_milp(obj, bloques, integralidad, ub_total, integralidad.copy(), limite)
    x = np.rint(solucion[:s]).astype(int)
    cubiertos = np.asarray(cobertura @ x).astype(int)
    faltan = np.maximum(0, np.array(req) - cubiertos)
    sobran = np.maximum(0, cubiertos - np.array(req))
    usados = [{"name": cands[j]["name"], "start": cands[j]["start"], "length": cands[j]["length"], "breaks": cands[j]["breaks"], "cost": cands[j]["cost"], "agents": int(x[j])}
              for j in range(s) if x[j] > 0]
    costo_total = float(sum(u["cost"] * u["agents"] for u in usados)) + (float(penalizacion) * float(faltan.sum()) if penalizacion is not None else 0.0)
    return ShiftPlanResult(shifts=usados, coverage=cubiertos.tolist(), required=req, surplus=sobran.tolist(), shortfall=faltan.tolist(), total_agents=int(x.sum()),
                           total_cost=costo_total, status=estado)


# ---------------------------------------------------------------------------
# Turnos y objetivo de servicio del día a la vez
# ---------------------------------------------------------------------------

MAX_BINARIAS = 300_000          # variables binarias (intervalo, agentes) del programa entero de turnos con objetivo de servicio
HOLGURA_TABLA = 0.25            # la tabla de cada intervalo llega hasta los agentes que cumplen objetivos cuatro veces más estrictos


@dataclass
class ShiftServicePlanResult(ShiftPlanResult):
    """Plan de turnos que cumple los objetivos de servicio del día con el menor costo (turnos y servicio decididos a la vez).

    Hereda los campos de ``ShiftPlanResult``; aquí ``required`` son los agentes que **cada intervalo necesitaría por sí mismo** para cumplir los objetivos, y
    ``surplus``/``shortfall`` la distancia de la cobertura a ese requisito: el plan puede quedar por debajo en unos intervalos (faltante) y por encima en otros
    siempre que el día cumpla.

    Attributes
    ----------
    evaluation : IntervalResult
        Indicadores por intervalo y del día con la cobertura del plan (SIPP).
    baseline : ShiftPlanResult or None
        El plan que cubre el requisito de cada intervalo con los mismos turnos (el método en dos pasos: dotar y luego cubrir); ``None`` si ese plan no existe.
    targets : dict
        Los objetivos pedidos: ``max_abandon`` y ``min_service_level`` (por clase), ``max_wait_prob`` y ``t``.
    """

    evaluation: IntervalResult
    baseline: ShiftPlanResult | None
    targets: dict

    def summary(self) -> str:
        d = self.evaluation.daily
        lineas = [super().summary()]
        texto = _t("staffing.etiqueta.summary.dia", p_wait=d["p_wait"], p_ab=d["p_abandon"])
        if d["service_level"] is not None:
            texto += _t("staffing.etiqueta.summary.dia_nivel", nivel=d["service_level"], t=self.evaluation.t)
        lineas.append(texto)
        if self.baseline is not None and self.baseline.total_cost > 0.0:
            ahorro = 1.0 - self.total_cost / self.baseline.total_cost
            lineas.append(_t("staffing.etiqueta.summary.comparacion", base=self.baseline.total_cost, ahorro=ahorro))
        return "\n".join(lineas)

    def __str__(self) -> str:
        return self.summary()


def erlang_a_shift_plan(
    lam: object,
    mu: float | Sequence[float],
    theta: float | Sequence[float],
    *,
    interval: float = 1.0,
    n_intervals: int | None = None,
    max_abandon: float | Sequence[float | None] | None = None,
    max_wait_prob: float | None = None,
    min_service_level: float | Sequence[float | None] | None = None,
    t: float | None = None,
    shifts: object = None,
    shift_length: object = None,
    starts: object = None,
    breaks: object = None,
    break_window: object = None,
    break_length: int = 1,
    cyclic: bool = False,
    fixed_cost: float = 0.0,
    cost_per_interval: float = 1.0,
    paid_breaks: bool = False,
    max_per_shift: int | None = None,
    max_agents: int | None = None,
    min_servers: int | Sequence[int] = 0,
    c_max: int = 10_000,
    time_limit: float | None = None,
    method: str = "auto",
    n_customers: int = 100_000,
    n_replications: int = 8,
    seed: int | None = 12345,
) -> ShiftServicePlanResult:
    """Plan de turnos de menor costo que cumple los objetivos de servicio del **día completo**: los turnos y el servicio se deciden a la vez.

    El método en dos pasos (``erlang_a_intervals_servers`` y luego ``plan_shifts``) exige que cada intervalo tenga los agentes que necesitaría por sí solo, y los
    turnos, que son bloques, dejan sobrantes. Aquí la cobertura de cada intervalo es una consecuencia de los turnos elegidos y lo único que se exige es que el
    **día** cumpla (P(abandono) y nivel de servicio de cada clase ponderados por sus llegadas, P(esperar) del sistema): un intervalo puede quedar por debajo de
    su requisito si otro, que los turnos dejan de todos modos con sobrantes, lo compensa. Es un programa entero exacto para el enfoque SIPP: los indicadores de cada
    intervalo con 0, 1, 2… agentes se calculan de antemano (``erlang_a``/``erlang_a_classes``) y entran como coeficientes; el solver elige turnos y, a la vez,
    cuántos agentes «cuentan» en cada intervalo. Los indicadores solo mejoran al añadir agentes, así que contar menos que la cobertura real es siempre válido.
    La tabla de cada intervalo llega hasta los agentes que cumplen objetivos cuatro veces más estrictos; entre planes de igual costo se elige el de menos personas.

    Parameters
    ----------
    lam, mu, theta, interval, n_intervals
        Igual que en ``erlang_a_intervals``.
    max_abandon, max_wait_prob, min_service_level, t
        Objetivos del día, igual que en ``erlang_a_intervals_servers``: al menos uno.
    shifts, shift_length, starts, breaks, break_window, break_length, cyclic, fixed_cost, cost_per_interval, paid_breaks, max_per_shift, max_agents, time_limit
        Los turnos candidatos y sus costos, igual que en ``plan_shifts`` (en intervalos).
    min_servers : int or sequence of int
        Cobertura mínima de cada intervalo (un entero para todos o uno por intervalo; por defecto 0).
    c_max : int
        Cota superior de agentes por intervalo para calcular los requisitos (por defecto 10 000).
    method, n_customers, n_replications, seed
        Cómo se evalúa cada tamaño en los casos con varias clases: igual que en ``erlang_a_classes_servers``.

    Returns
    -------
    ShiftServicePlanResult
        Los turnos con sus personas, la cobertura, los indicadores del día, y el plan en dos pasos (``baseline``) para comparar.

    Raises
    ------
    ValueError
        Si no hay turnos candidatos o alguno no cabe en el día, si los objetivos del día no se pueden cumplir con esos turnos y límites, si hay demasiadas variables, o si algún argumento está fuera de su dominio. También los de ``erlang_a_intervals_servers`` y ``plan_shifts``.
    TypeError
        Si un argumento no es del tipo esperado.

    Examples
    --------
    >>> r = erlang_a_shift_plan([3.0, 7.0, 12.0, 12.0, 8.0, 4.0], mu=1.0, theta=0.2, max_abandon=0.02, shift_length=3, break_window=(1, 1))
    >>> r.total_cost, r.baseline.total_cost
    (60.0, 64.0)
    """
    from scipy.sparse import csr_matrix

    tasas, h = _demanda(lam, interval, n_intervals)
    n, k_clases = tasas.shape
    mus, ths = _por_clase(mu, "mu", k_clases), _por_clase(theta, "theta", k_clases)
    metodo = _metodo(method)
    c_max = as_int_positive(c_max, "c_max", max=10**6)
    minimos = _enteros_por_intervalo(min_servers, "min_servers", n)
    max_ab, min_sl, pw_max, espera = _validar_objetivos(k_clases, max_abandon, max_wait_prob, min_service_level, t)
    n_cust = as_int_positive(n_customers, "n_customers")
    n_rep = as_int_positive(n_replications, "n_replications", max=MAX_REPLICAS)
    cands, m_agents, limite = _turnos_y_limites(n, shifts, shift_length, starts, breaks, break_window, break_length, cyclic, fixed_cost, cost_per_interval, paid_breaks,
                                                max_per_shift, max_agents, time_limit)
    est = _Estacionario(mus, ths, espera, metodo, n_cust, n_rep, seed)
    s = len(cands)
    lams = [tuple(float(x) for x in fila) for fila in tasas]
    activos = [i for i in range(n) if tasas[i].sum() > 0.0]
    estrictos = ([None if a is None else a * HOLGURA_TABLA for a in max_ab], [None if v is None else 1.0 - (1.0 - v) * HOLGURA_TABLA for v in min_sl],
                 None if pw_max is None else pw_max * HOLGURA_TABLA)
    # Requisito de cada intervalo por sí solo y tope de su tabla (objetivos más estrictos).
    requisito = [_dotar_intervalo(lams[i], mus, ths, max_ab, min_sl, pw_max, espera, c_max, metodo, n_cust, n_rep, seed, minimos[i]) for i in range(n)]
    tope_i = [max(requisito[i], minimos[i], 1) if i in activos else minimos[i] for i in range(n)]
    for i in activos:
        tope_i[i] = max(tope_i[i], _dotar_intervalo(lams[i], mus, ths, estrictos[0], estrictos[1], estrictos[2], espera, c_max, metodo, n_cust, n_rep, seed, minimos[i]))
    n_binarias = sum(tope_i[i] + 1 for i in activos)
    if n_binarias > MAX_BINARIAS:
        raise ValueError(_t("staffing.error.demasiadas_variables", n=n_binarias, max=MAX_BINARIAS))
    desplaza = {}
    pos = s
    for i in activos:
        desplaza[i] = pos
        pos += tope_i[i] + 1
    n_var = pos
    cobertura = _matriz_cobertura(cands, n)
    metas = _metas(tasas, h, max_ab, min_sl, pw_max)
    filas: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    lb: list[float] = []
    ub_fila: list[float] = []

    def fila(coefs: Sequence[tuple[int, float]], lo: float, hi: float) -> None:
        r = len(lb)
        for c, v in coefs:
            filas.append(r)
            cols.append(c)
            vals.append(v)
        lb.append(lo)
        ub_fila.append(hi)

    cober = cobertura.tocsr()
    for i in range(n):
        turnos_i = [(j, float(cober[i, j])) for j in cober[i].indices]
        if i in activos:
            y0 = desplaza[i]
            fila([(y0 + c, 1.0) for c in range(tope_i[i] + 1)], 1.0, 1.0)                                    # un solo valor «efectivo» por intervalo
            fila([(y0 + c, float(c)) for c in range(1, tope_i[i] + 1)] + [(j, -v) for j, v in turnos_i], -np.inf, 0.0)    # y no cuenta más agentes que la cobertura
        if minimos[i] > 0:
            fila(turnos_i, float(minimos[i]), np.inf)
    for tipo, k, cota, w in metas:
        coefs = []
        for i in activos:
            if w[i] <= 0.0:
                continue
            for c in range(tope_i[i] + 1):
                r = est(lams[i], c)
                v = r["pw"] if tipo == "pw" else (r["pab"][k] if tipo == "ab" else r["sl"][k])  # type: ignore[index]
                coefs.append((desplaza[i] + c, float(w[i]) * float(v)))
        rhs = cota * float(w.sum())
        if tipo == "sl":
            fila(coefs, rhs, np.inf)
        else:
            fila(coefs, -np.inf, rhs)
    if m_agents is not None:
        fila([(j, 1.0) for j in range(s)], 0.0, float(m_agents))
    A = csr_matrix((vals, (filas, cols)), shape=(len(lb), n_var))
    tope_x = max(tope_i) if tope_i else 1
    ub = np.concatenate([[min(tope_x, cd["max"]) if cd["max"] is not None else tope_x for cd in cands], np.ones(n_var - s)]).astype(float)
    obj = np.concatenate([[cd["cost"] for cd in cands], np.zeros(n_var - s)]).astype(float)
    personas = np.concatenate([np.ones(s), np.zeros(n_var - s)])
    solucion, estado = _resolver_milp(obj, [(A, np.array(lb), np.array(ub_fila))], np.ones(n_var), ub, personas, limite)
    x = np.rint(solucion[:s]).astype(int)
    cubiertos = np.asarray(cobertura @ x).astype(int)
    usados = [{"name": cands[j]["name"], "start": cands[j]["start"], "length": cands[j]["length"], "breaks": cands[j]["breaks"], "cost": cands[j]["cost"], "agents": int(x[j])}
              for j in range(s) if x[j] > 0]
    req = np.array(requisito)
    evaluacion = _evaluar_intervalos(tasas, h, cubiertos.tolist(), est)
    try:
        base: ShiftPlanResult | None = plan_shifts(requisito, shifts=shifts, shift_length=shift_length, starts=starts, breaks=breaks, break_window=break_window,
                                                    break_length=break_length, cyclic=cyclic, fixed_cost=fixed_cost, cost_per_interval=cost_per_interval,
                                                    paid_breaks=paid_breaks, max_per_shift=max_per_shift, max_agents=max_agents, time_limit=time_limit)
    except ValueError:
        base = None
    return ShiftServicePlanResult(
        shifts=usados, coverage=cubiertos.tolist(), required=[int(v) for v in req], surplus=np.maximum(0, cubiertos - req).tolist(), shortfall=np.maximum(0, req - cubiertos).tolist(),
        total_agents=int(x.sum()), total_cost=float(sum(u["cost"] * u["agents"] for u in usados)), status=estado, evaluation=evaluacion, baseline=base,
        targets={"max_abandon": max_ab, "min_service_level": min_sl, "max_wait_prob": pw_max, "t": espera})


# ---------------------------------------------------------------------------
# Simulación del día con demanda y agentes que cambian por intervalo
# ---------------------------------------------------------------------------

MAX_DIAS_CALENTAMIENTO = 30


def _replica_dia(tasas: np.ndarray, h: float, servidores: Sequence[int], mus: Sequence[float], ths: Sequence[float], rng: np.random.Generator, dias_previos: int,
                 t: float | None, servicio_d: Sequence[tuple[str, float]], paciencia_d: Sequence[tuple[str, float]]) -> dict[str, np.ndarray]:
    """Un día simulado (tras ``dias_previos`` días de calentamiento con la misma demanda y dotación): llegadas de Poisson no homogéneas por intervalo y clase,
    prioridad no expropiativa, abandono en cola y agentes que cambian en cada frontera de intervalo.

    Si el número de agentes baja, quien está en servicio termina su llamada (la capacidad solo limita los servicios nuevos). Devuelve, por intervalo y clase de
    llegada, las llegadas, los abandonos, la espera total y los atendidos con espera ≤ *t*, y por intervalo, quienes tuvieron que esperar.
    """
    n, k_clases = tasas.shape
    dias = dias_previos + 1
    conteos = rng.poisson(np.tile(tasas * h, (dias, 1)))
    total = int(conteos.sum())
    celdas = np.repeat(np.arange(dias * n * k_clases), conteos.ravel())
    g = celdas // k_clases
    clase_arr = celdas % k_clases
    llegada = (g + rng.random(total)) * h
    orden = np.argsort(llegada, kind="stable")
    llegada, g, clase_arr = llegada[orden], g[orden], clase_arr[orden]
    servicio = _muestrear(rng, servicio_d, clase_arr, mus, total).tolist()
    paciencia = _muestrear(rng, paciencia_d, clase_arr, ths, total).tolist()
    llegada_l, clase = llegada.tolist(), clase_arr.tolist()
    capacidad = np.tile(np.asarray(servidores, dtype=int), dias).tolist()
    n_frontera = dias * n
    espera = [0.0] * total
    abandono = bytearray(total)
    encolado = bytearray(total)
    colas: list[collections.deque] = [collections.deque() for _ in range(k_clases)]
    salidas: list[float] = []
    ocupados = 0
    cap = capacidad[0]
    sig = 1
    i = 0
    inf = math.inf

    def servir(ahora: float) -> bool:
        nonlocal ocupados
        for cola in colas:
            while cola:
                j = cola.popleft()
                w = ahora - llegada_l[j]
                if w > paciencia[j]:
                    abandono[j] = 1
                    espera[j] = paciencia[j]
                else:
                    espera[j] = w
                    ocupados += 1
                    heapq.heappush(salidas, ahora + servicio[j])
                    return True
        return False

    while True:
        hay_cola = any(colas)
        if i >= total and not salidas and not hay_cola:
            break
        ta = llegada_l[i] if i < total else inf
        td = salidas[0] if salidas else inf
        tf = sig * h if sig < n_frontera else inf
        if ta == inf and td == inf and (tf == inf or not hay_cola):
            break
        if tf <= ta and tf <= td:
            cap = capacidad[sig]
            sig += 1
            while ocupados < cap and servir(tf):
                pass
        elif ta <= td:
            if ocupados < cap:
                ocupados += 1
                heapq.heappush(salidas, ta + servicio[i])
            else:
                colas[clase[i]].append(i)
                encolado[i] = 1
            i += 1
        else:
            heapq.heappop(salidas)
            ocupados -= 1
            if ocupados < cap:
                servir(td)
    for cola in colas:                                       # sin agentes hasta el final: quien sigue en cola acaba abandonando
        for j in cola:
            abandono[j] = 1
            espera[j] = paciencia[j]
    medido = g >= dias_previos * n
    im = (g - dias_previos * n)[medido]
    cl = clase_arr[medido]
    esp = np.asarray(espera)[medido]
    ab = np.frombuffer(abandono, dtype=np.uint8)[medido].astype(bool) if total else np.zeros(0, dtype=bool)
    enc = np.frombuffer(encolado, dtype=np.uint8)[medido].astype(bool) if total else np.zeros(0, dtype=bool)
    celda = im * k_clases + cl
    forma = (n, k_clases)
    salida = {
        "n": np.bincount(celda, minlength=n * k_clases).astype(float).reshape(forma),
        "abandonos": np.bincount(celda, weights=ab, minlength=n * k_clases).reshape(forma),
        "espera": np.bincount(celda, weights=esp, minlength=n * k_clases).reshape(forma),
        "esperan": np.bincount(im, weights=enc, minlength=n),
    }
    if t is not None:
        salida["nivel"] = np.bincount(celda, weights=(~ab) & (esp <= t), minlength=n * k_clases).reshape(forma)
    return salida


def _ic(valores: np.ndarray) -> tuple[float, float]:
    """Media y semiancho del intervalo del 95 % (t de Student) de los valores por réplica, ignorando las réplicas sin llegadas (NaN)."""
    v = valores[~np.isnan(valores)]
    if v.size == 0:
        return _NAN, _NAN
    if v.size < 2:
        return float(v.mean()), _NAN
    return float(v.mean()), float(t_cuantil_975(v.size - 1) * v.std(ddof=1) / math.sqrt(v.size))


def _razon(num: np.ndarray, den: np.ndarray) -> np.ndarray:
    """Cociente por réplica con NaN donde no hay llegadas."""
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(den > 0.0, num / np.where(den > 0.0, den, 1.0), np.nan)


@dataclass
class IntervalSimulationResult:
    """Indicadores simulados de cada intervalo del día y del día completo, con intervalos de confianza del 95 %.

    Attributes
    ----------
    interval : float
        Duración de cada intervalo.
    rates : numpy.ndarray
        Tasas de llegada por intervalo y clase (n × K).
    servers : list[int]
        Agentes de cada intervalo.
    n_replications, warm_days : int
        Días simulados y días previos descartados.
    t : float or None
        Tiempo de espera del nivel de servicio.
    intervals : list[dict]
        Por intervalo: ``interval``, ``start``, ``end``, ``lam``, ``servers``, ``arrivals`` (promedio por día), ``p_wait``, ``p_abandon``, ``Wq`` y, con ``t``,
        ``service_level`` (de todas las clases), cada uno con su ``_halfwidth``, y ``classes`` con los mismos por clase (``p_abandon``, ``Wq``, ``service_level``).
    daily : dict
        Lo mismo para el día completo: ``arrivals``, ``p_wait``, ``p_abandon``, ``Wq``, ``service_level`` (con sus semianchos), ``classes``, ``agent_intervals`` y
        ``agent_time``.
    arrivals, service, patience : list[tuple[str, float]]
        Distribución de las llegadas (siempre Poisson no homogénea), el servicio y la paciencia de cada clase.
    """

    interval: float
    rates: np.ndarray
    servers: list[int]
    n_replications: int
    warm_days: int
    t: float | None
    intervals: list[dict]
    daily: dict
    arrivals: list[tuple[str, float]]
    service: list[tuple[str, float]]
    patience: list[tuple[str, float]]

    def to_frame(self) -> pd.DataFrame:
        """Una fila por intervalo: cada estimación seguida de su semiancho."""
        filas = []
        for f in self.intervals:
            fila = {
                _t("staffing.cabecera.to_frame.intervalo"): f["interval"], _t("staffing.cabecera.to_frame.inicio"): f["start"], _t("staffing.cabecera.to_frame.fin"): f["end"],
                "λ": float(sum(f["lam"])), _t("staffing.cabecera.to_frame.agentes"): f["servers"], _t("staffing.cabecera.to_frame.llegadas_dia"): f["arrivals"],
                _t("staffing.cabecera.to_frame.p_esperar"): f["p_wait"], _t("staffing.cabecera.to_frame.semiancho_p_esperar"): f["p_wait_halfwidth"],
                _t("advanced.cabecera.to_frame.p_abandono"): f["p_abandon"], _t("advanced.cabecera.to_frame.semiancho_p_abandono"): f["p_abandon_halfwidth"],
                _t("advanced.texto_en_expresion.summary.wq"): f["Wq"], _t("advanced.cabecera.to_frame.semiancho_wq_clase"): f["wq_halfwidth"],
            }
            if self.t is not None:
                fila[_t("advanced.cabecera.to_frame.nivel_servicio")] = f["service_level"]
                fila[_t("advanced.cabecera.to_frame.semiancho_nivel")] = f["service_level_halfwidth"]
            filas.append(fila)
        return pd.DataFrame(filas)

    def summary(self) -> str:
        d = self.daily
        k_clases = self.rates.shape[1]
        lineas = [_t("staffing.etiqueta.summary.simulacion", n=len(self.intervals), h=self.interval, r=self.n_replications, w=self.warm_days, agentes=d["agent_intervals"])]
        if any(e != _EXPONENCIAL for dists in (self.service, self.patience) for e in dists):
            lineas.append(_t("staffing.etiqueta.summary.simulacion_distribuciones", servicio=_texto_distribuciones(self.service), paciencia=_texto_distribuciones(self.patience)))
        texto = _t("staffing.etiqueta.summary.dia_simulado", p_wait=d["p_wait"], hw_w=d["p_wait_halfwidth"], p_ab=d["p_abandon"], hw_ab=d["p_abandon_halfwidth"])
        if d["service_level"] is not None:
            texto += _t("staffing.etiqueta.summary.dia_simulado_nivel", nivel=d["service_level"], hw=d["service_level_halfwidth"], t=self.t)
        lineas.append(texto)
        if k_clases > 1:
            for c in d["classes"]:
                lineas.append(_t("staffing.etiqueta.summary.dia_clase", k=c["class_id"], p_ab=c["p_abandon"], hw=c["p_abandon_halfwidth"]))
        lineas.append(self.to_frame().to_string(index=False))
        return "\n".join(lineas)

    def __str__(self) -> str:
        return self.summary()


def monte_carlo_erlang_a_intervals(
    lam: object,
    mu: float | Sequence[float],
    theta: float | Sequence[float],
    servers: int | Sequence[int],
    *,
    interval: float = 1.0,
    n_intervals: int | None = None,
    n_replications: int = 200,
    warm_days: int = 0,
    t: float | None = None,
    seed: int | None = None,
    service: object = None,
    patience: object = None,
) -> IntervalSimulationResult:
    """Simula días completos con demanda y agentes que cambian por intervalo, y mide lo que el enfoque SIPP no ve: el arrastre de la cola entre intervalos.

    Cada réplica es un día: llegadas de Poisson **no homogéneas** (tasa constante dentro de cada intervalo, por clase), prioridad no expropiativa, abandono en
    cola y los agentes de cada intervalo (al bajar la dotación, quien está en servicio termina su llamada). Cada estimación trae el semiancho de su intervalo
    de confianza del 95 % (t de Student sobre los días). Es lo que hay que usar para comprobar una dotación o un plan de turnos: justo después de un pico, o
    cuando los agentes bajan, el abandono real supera al de ``erlang_a_intervals``.

    Con ``warm_days`` > 0 cada día va precedido de esos días descartados con la misma demanda y dotación (un régimen periódico: el día empieza con la cola y los
    servicios que dejó el anterior); por defecto el día empieza vacío (el centro abre). ``service`` y ``patience`` admiten las mismas distribuciones que
    ``monte_carlo_erlang_a``.

    Parameters
    ----------
    lam, mu, theta, servers, interval, n_intervals
        Igual que en ``erlang_a_intervals``.
    n_replications : int
        Días simulados (≥ 2, por defecto 200).
    warm_days : int
        Días previos descartados antes de cada día medido (0 a 30; por defecto 0).
    t : float, optional
        Si se indica, estima también el nivel de servicio.
    seed : int, optional
        Semilla (entero ≥ 0) para reproducir el resultado.
    service, patience : str, tuple or sequence, optional
        Distribución del servicio y de la paciencia, como en ``monte_carlo_erlang_a``.

    Returns
    -------
    IntervalSimulationResult
        Por intervalo y para el día: P(abandono), Wq, P(esperar) y, con ``t``, nivel de servicio, con su semiancho; y lo mismo por clase.

    Raises
    ------
    ValueError
        Si la demanda o los agentes no cuadran, si ``n_replications`` < 2, ``warm_days`` está fuera de 0 a 30, ``seed`` es negativa o el total de llegadas esperadas supera 50 000 000. También si una distribución es inválida.
    TypeError
        Si un argumento no es numérico, ``seed`` no es un entero o ``servers`` no son enteros.

    Examples
    --------
    >>> r = monte_carlo_erlang_a_intervals([8.0, 12.0, 10.0], 1.0, 0.2, [8, 11, 10], n_replications=20, seed=3)
    >>> [round(x["p_abandon"], 2) for x in r.intervals]
    [0.0, 0.01, 0.02]
    """
    tasas, h = _demanda(lam, interval, n_intervals)
    n, k_clases = tasas.shape
    mus, ths = _por_clase(mu, "mu", k_clases), _por_clase(theta, "theta", k_clases)
    c = _enteros_por_intervalo(servers, "servers", n)
    n_rep = as_int_positive(n_replications, "n_replications", max=MAX_REPLICAS)
    if n_rep < 2:
        raise ValueError(_t("advanced.error.monte_carlo_erlang_a.replicas_minimo"))
    nombre_warm = "warm_days"
    if isinstance(warm_days, (bool, np.bool_)) or not isinstance(warm_days, (int, np.integer)):
        raise TypeError(_t("staffing.error.entero_tipo", nombre=nombre_warm, tipo=type(warm_days).__name__))
    if not 0 <= warm_days <= MAX_DIAS_CALENTAMIENTO:
        raise ValueError(_t("staffing.error.calentamiento_rango", max=MAX_DIAS_CALENTAMIENTO))
    esperadas = float(tasas.sum() * h) * (int(warm_days) + 1) * n_rep
    if esperadas > MAX_CLIENTES_TOTAL:
        raise ValueError(_t("staffing.error.demasiadas_llegadas", total=int(esperadas), max=MAX_CLIENTES_TOTAL))
    espera_t = None if t is None else as_nonneg(t, "t")
    if seed is not None:
        if isinstance(seed, bool) or not isinstance(seed, (int, np.integer)):
            raise TypeError(_t("advanced.error.monte_carlo_erlang_a.seed_tipo", valor=seed))
        if seed < 0:
            raise ValueError(_t("advanced.error.monte_carlo_erlang_a.seed_negativa", valor=seed))
    servicio_d = _distribuciones(service, "service", k_clases)
    paciencia_d = _distribuciones(patience, "patience", k_clases)
    flujos = [np.random.default_rng(s) for s in np.random.SeedSequence(seed).spawn(n_rep)]
    reps = [_replica_dia(tasas, h, c, mus, ths, g, int(warm_days), espera_t, servicio_d, paciencia_d) for g in flujos]

    def apila(clave: str) -> np.ndarray:
        return np.array([r[clave] for r in reps])          # (réplicas, n, K) o (réplicas, n)

    llegadas, abandonos, espera, esperan = apila("n"), apila("abandonos"), apila("espera"), apila("esperan")
    nivel = apila("nivel") if espera_t is not None else None
    tot_llegadas = llegadas.sum(axis=2)                    # (réplicas, n)

    def estima(num: np.ndarray, den: np.ndarray) -> tuple[float, float]:
        return _ic(_razon(num, den))

    filas = []
    for i in range(n):
        f: dict = {"interval": i, "start": i * h, "end": (i + 1) * h, "lam": [float(x) for x in tasas[i]], "servers": c[i], "arrivals": float(tot_llegadas[:, i].mean())}
        f["p_wait"], f["p_wait_halfwidth"] = estima(esperan[:, i], tot_llegadas[:, i])
        f["p_abandon"], f["p_abandon_halfwidth"] = estima(abandonos[:, i].sum(axis=1), tot_llegadas[:, i])
        f["Wq"], f["wq_halfwidth"] = estima(espera[:, i].sum(axis=1), tot_llegadas[:, i])
        if nivel is not None:
            f["service_level"], f["service_level_halfwidth"] = estima(nivel[:, i].sum(axis=1), tot_llegadas[:, i])
        f["classes"] = []
        for k in range(k_clases):
            cl: dict = {"class_id": k}
            cl["p_abandon"], cl["p_abandon_halfwidth"] = estima(abandonos[:, i, k], llegadas[:, i, k])
            cl["Wq"], cl["wq_halfwidth"] = estima(espera[:, i, k], llegadas[:, i, k])
            if nivel is not None:
                cl["service_level"], cl["service_level_halfwidth"] = estima(nivel[:, i, k], llegadas[:, i, k])
            f["classes"].append(cl)
        filas.append(f)
    dia_llegadas = tot_llegadas.sum(axis=1)
    d: dict = {"arrivals": float(dia_llegadas.mean()), "agent_intervals": int(sum(c)), "agent_time": float(sum(c)) * h}
    d["p_wait"], d["p_wait_halfwidth"] = estima(esperan.sum(axis=1), dia_llegadas)
    d["p_abandon"], d["p_abandon_halfwidth"] = estima(abandonos.sum(axis=(1, 2)), dia_llegadas)
    d["Wq"], d["wq_halfwidth"] = estima(espera.sum(axis=(1, 2)), dia_llegadas)
    d["service_level"], d["service_level_halfwidth"] = (estima(nivel.sum(axis=(1, 2)), dia_llegadas) if nivel is not None else (None, None))  # type: ignore[assignment]
    d["classes"] = []
    for k in range(k_clases):
        cl = {"class_id": k}
        cl["p_abandon"], cl["p_abandon_halfwidth"] = estima(abandonos[:, :, k].sum(axis=1), llegadas[:, :, k].sum(axis=1))
        cl["Wq"], cl["wq_halfwidth"] = estima(espera[:, :, k].sum(axis=1), llegadas[:, :, k].sum(axis=1))
        if nivel is not None:
            cl["service_level"], cl["service_level_halfwidth"] = estima(nivel[:, :, k].sum(axis=1), llegadas[:, :, k].sum(axis=1))
        d["classes"].append(cl)
    return IntervalSimulationResult(interval=h, rates=tasas, servers=list(c), n_replications=n_rep, warm_days=int(warm_days), t=espera_t, intervals=filas, daily=d,
                                    arrivals=[_EXPONENCIAL] * k_clases, service=servicio_d, patience=paciencia_d)
