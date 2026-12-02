"""Evaluación y dotación por intervalo (0.6.0): ``erlang_a_intervals`` y ``erlang_a_intervals_servers``.

Oráculos: los modelos de un solo intervalo (``erlang_a``, ``erlang_a_classes``, ``erlang_a_servers``, ``erlang_a_classes_servers``) aplicados a mano a cada
intervalo; las medias ponderadas del día calculadas aparte; y, para la dotación diaria, la fuerza bruta sobre todas las combinaciones de agentes.
"""
import functools
import itertools
import math

import numpy as np
import pytest

import walopy as wl
from walopy.staffing import _demanda

LAM = [8.0, 12.0, 20.0, 14.0]
MU, TH = 1.0, 0.2


# --- la demanda ----------------------------------------------------------------------------------------------------------------------------------------

def test_lista_matriz_y_funcion():
    tasas, h = _demanda([1.0, 2.0, 3.0], 0.5, None)
    assert tasas.shape == (3, 1) and h == 0.5
    tasas, _ = _demanda([[1.0, 2.0], [3.0, 4.0]], 1.0, 2)
    assert tasas.shape == (2, 2) and tasas[1, 1] == 4.0
    lineal, _ = _demanda(lambda t: t, 2.0, 4)                     # el promedio de una recta en [a, b] es su punto medio (la regla del punto medio es exacta)
    assert lineal[:, 0] == pytest.approx([1.0, 3.0, 5.0, 7.0])
    cuadratica, _ = _demanda(lambda t: t * t, 1.0, 3)             # ∫ t² / h = i² + i + 1/3
    assert cuadratica[:, 0] == pytest.approx([1 / 3, 7 / 3, 19 / 3], rel=1e-2)
    vector, _ = _demanda(lambda t: [t, 2 * t], 1.0, 2)
    assert vector.shape == (2, 2) and vector[:, 1] == pytest.approx(2 * vector[:, 0])


@pytest.mark.parametrize("lam, n, exc", [
    ("abc", None, TypeError), (5.0, None, TypeError), ({"a": 1}, None, TypeError), ([["a", "b"]], None, TypeError), ([True, False], None, TypeError),
    ([], None, ValueError), ([[]], None, ValueError), ([[[1.0]]], None, ValueError),
    ([1.0, -1.0], None, ValueError), ([1.0, float("nan")], None, ValueError), ([1.0, float("inf")], None, ValueError), ([0.0, 0.0], None, ValueError),
    ([1.0, 2.0], 3, ValueError), ([1.0, 2.0], 0, ValueError), ([[1.0] * 7], None, ValueError),
    (lambda t: 1.0, None, ValueError), (lambda t: 1.0, 0, ValueError),
    (lambda t: [1.0] if t < 1 else [1.0, 2.0], 3, ValueError), (lambda t: -1.0, 2, ValueError), (lambda t: [[1.0]], 2, ValueError),
])
def test_demanda_invalida(lam, n, exc):
    with pytest.raises(exc):
        _demanda(lam, 1.0, n)


@pytest.mark.parametrize("h", [0.0, -1.0, float("nan"), "a", None])
def test_duracion_del_intervalo_invalida(h):
    with pytest.raises((ValueError, TypeError)):
        _demanda([1.0], h, None)


# --- evaluación estacionaria por intervalo -------------------------------------------------------------------------------------------------------------

def test_una_clase_coincide_con_erlang_a_en_cada_intervalo():
    c = [10, 14, 22, 17]
    r = wl.erlang_a_intervals(LAM, MU, TH, c, interval=0.5, t=0.5)
    for f, lam_i, c_i in zip(r.intervals, LAM, c):
        ref = wl.erlang_a(lam_i, MU, TH, c_i)
        assert f["p_abandon"] == [pytest.approx(ref.params["P(abandono)"], rel=1e-12)]
        assert f["p_wait"] == pytest.approx(ref.params["P(esperar)"], rel=1e-12)
        assert f["service_level"] == [pytest.approx(wl.erlang_a_service_level(lam_i, MU, TH, c_i, 0.5), rel=1e-12)]
        assert f["load"] == pytest.approx(lam_i / MU) and f["servers"] == c_i and f["method"] == "exact"
    assert [f["start"] for f in r.intervals] == [0.0, 0.5, 1.0, 1.5] and r.intervals[-1]["end"] == 2.0


def test_dos_clases_coinciden_con_erlang_a_classes_y_la_clase_ausente_se_ignora():
    tasas = [[1.0, 2.0], [0.0, 3.0], [1.5, 0.0]]
    mus, ths = [2.0, 0.7], [0.6, 0.3]
    r = wl.erlang_a_intervals(tasas, mus, ths, [4, 4, 4], t=0.4)
    ref = wl.erlang_a_classes([1.0, 2.0], mus, ths, 4)
    assert r.intervals[0]["p_abandon"] == pytest.approx([x["p_abandon"] for x in ref.classes], rel=1e-12)
    assert r.intervals[0]["p_wait"] == pytest.approx(ref.p_wait)
    assert r.intervals[0]["service_level"] == pytest.approx(wl.erlang_a_classes_service_level([1.0, 2.0], mus, ths, 4, 0.4), rel=1e-12)
    solo = wl.erlang_a(3.0, 0.7, 0.3, 4)                                # intervalo 1: solo llega la clase 1
    assert math.isnan(r.intervals[1]["p_abandon"][0]) and r.intervals[1]["p_abandon"][1] == pytest.approx(solo.params["P(abandono)"], rel=1e-12)
    assert r.intervals[2]["p_abandon"][0] == pytest.approx(wl.erlang_a(1.5, 2.0, 0.6, 4).params["P(abandono)"], rel=1e-12) and math.isnan(r.intervals[2]["p_abandon"][1])


def test_agregados_del_dia_son_las_medias_ponderadas_por_las_llegadas():
    c = [10, 14, 22, 17]
    r = wl.erlang_a_intervals(LAM, MU, TH, c, interval=2.0, t=0.5)
    llegadas = [x * 2.0 for x in LAM]
    pab = [f["p_abandon"][0] for f in r.intervals]
    sl = [f["service_level"][0] for f in r.intervals]
    pw = [f["p_wait"] for f in r.intervals]
    d = r.daily
    assert d["arrivals"] == pytest.approx(sum(llegadas))
    assert d["p_abandon"] == pytest.approx(sum(a * w for a, w in zip(pab, llegadas)) / sum(llegadas))
    assert d["service_level"] == pytest.approx(sum(a * w for a, w in zip(sl, llegadas)) / sum(llegadas))
    assert d["p_wait"] == pytest.approx(sum(a * w for a, w in zip(pw, llegadas)) / sum(llegadas))
    assert d["agent_intervals"] == sum(c) and d["agent_time"] == pytest.approx(2.0 * sum(c))
    assert d["classes"][0]["p_abandon"] == pytest.approx(d["p_abandon"])


def test_sin_agentes_todas_las_llegadas_abandonan_y_sin_llegadas_no_hay_indicadores():
    r = wl.erlang_a_intervals([5.0, 0.0, 5.0], MU, TH, [0, 3, 6], t=1.0)
    f = r.intervals
    assert f[0]["p_abandon"] == [1.0] and f[0]["service_level"] == [0.0] and f[0]["p_wait"] == 1.0
    assert math.isnan(f[1]["p_wait"]) and math.isnan(f[1]["p_abandon"][0]) and math.isnan(f[1]["service_level"][0])
    assert r.daily["arrivals"] == pytest.approx(10.0) and not math.isnan(r.daily["p_abandon"])
    assert r.daily["p_abandon"] == pytest.approx((1.0 * 5.0 + f[2]["p_abandon"][0] * 5.0) / 10.0)


def test_mas_agentes_reducen_el_abandono_en_cada_intervalo():
    pocas = wl.erlang_a_intervals(LAM, MU, TH, 14)
    muchas = wl.erlang_a_intervals(LAM, MU, TH, 22)
    assert all(b["p_abandon"][0] < a["p_abandon"][0] for a, b in zip(pocas.intervals, muchas.intervals))
    assert muchas.daily["p_abandon"] < pocas.daily["p_abandon"]


def test_con_la_funcion_de_t_es_igual_que_con_las_tasas_promedio():
    f = lambda t: 10.0 + 4.0 * t       # noqa: E731
    r1 = wl.erlang_a_intervals(f, MU, TH, 16, n_intervals=3, interval=1.0)
    r2 = wl.erlang_a_intervals([12.0, 16.0, 20.0], MU, TH, 16, interval=1.0)
    assert [x["p_abandon"][0] for x in r1.intervals] == pytest.approx([x["p_abandon"][0] for x in r2.intervals], rel=1e-9)


def test_casos_sin_modelo_exacto_usan_la_simulacion_y_el_forzado_falla():
    tres = wl.erlang_a_intervals([[0.5, 0.5, 0.5]] * 2, [1.0, 0.8, 0.5], [0.2] * 3, 3, n_customers=5_000, n_replications=3, seed=1)   # 3 clases con μ distintos: sin modelo exacto
    assert {f["method"] for f in tres.intervals} == {"simulation"} and all(0.0 < x < 1.0 for x in tres.intervals[0]["p_abandon"])
    with pytest.raises(ValueError):
        wl.erlang_a_intervals([[0.5, 0.5, 0.5]], [1.0, 0.8, 0.5], [0.2] * 3, 3, method="exact")
    forzado = wl.erlang_a_intervals([[1.0, 1.0]], 1.0, [0.3, 0.3], 3, method="simulation", n_customers=8_000, n_replications=3, seed=1)
    exacto = wl.erlang_a_intervals([[1.0, 1.0]], 1.0, [0.3, 0.3], 3)
    assert forzado.intervals[0]["method"] == "simulation" and exacto.intervals[0]["method"] == "exact"
    assert abs(forzado.intervals[0]["p_abandon"][0] - exacto.intervals[0]["p_abandon"][0]) < 0.03


def test_salida_en_tabla_y_texto():
    r = wl.erlang_a_intervals([[1.0, 2.0]] * 2, [2.0, 0.7], [0.6, 0.3], 4, t=0.4)
    df = r.to_frame()
    assert len(df) == 2 and "P(abandono) clase 1" in df.columns and "Nivel de servicio" in df.columns
    texto = str(r)
    assert "SIPP" in texto and "nivel de servicio" in texto and "Agentes" in texto
    wl.set_language("en")
    try:
        assert "Per-interval evaluation" in str(r) and "P(abandonment) class 1" in list(r.to_frame().columns)
    finally:
        wl.set_language("es")
    assert "Nivel de servicio" not in wl.erlang_a_intervals([1.0], MU, TH, 2).to_frame().columns


@pytest.mark.parametrize("kw, exc", [
    (dict(servers=[1, 2]), ValueError), (dict(servers=[1.5, 1, 1, 1]), TypeError), (dict(servers=[-1, 1, 1, 1]), ValueError), (dict(servers=[True, 1, 1, 1]), TypeError),
    (dict(servers="abc"), TypeError), (dict(servers=2.0), TypeError), (dict(servers=None), TypeError),
    (dict(servers=3, method="otro"), ValueError), (dict(servers=3, t=-1.0), ValueError), (dict(servers=3, n_intervals=9), ValueError),
    (dict(servers=3, interval=0.0), ValueError), (dict(servers=3, n_customers=0), ValueError), (dict(servers=3, n_replications=0), ValueError),
])
def test_validacion_de_la_evaluacion(kw, exc):
    kw.setdefault("servers", 3)
    with pytest.raises(exc):
        wl.erlang_a_intervals(LAM, MU, TH, **kw)


@pytest.mark.parametrize("mu, th", [(0.0, 0.2), (1.0, -0.2), ([1.0, 2.0], 0.2), ("a", 0.2), (1.0, None)])
def test_validacion_de_tasas_de_servicio_y_abandono(mu, th):
    with pytest.raises((ValueError, TypeError)):
        wl.erlang_a_intervals(LAM, mu, th, 3)


# --- dotación por intervalo ----------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("objetivos", [dict(max_abandon=0.02), dict(max_wait_prob=0.3), dict(min_service_level=0.9, t=0.5),
                                       dict(max_abandon=0.05, max_wait_prob=0.5, min_service_level=0.8, t=0.25)])
def test_dotacion_por_intervalo_coincide_con_erlang_a_servers(objetivos):
    r = wl.erlang_a_intervals_servers(LAM, MU, TH, **objetivos)
    assert r.objective == "interval"
    for lam_i, c_i in zip(LAM, r.servers):
        assert c_i == wl.erlang_a_servers(lam_i, MU, TH, **objetivos).servers
    assert r.total_agent_intervals == sum(r.servers) == r.evaluation.daily["agent_intervals"]


def test_el_numero_de_agentes_es_el_minimo_con_un_agente_menos_algun_objetivo_falla():
    r = wl.erlang_a_intervals_servers(LAM, MU, TH, max_abandon=0.02, min_service_level=0.85, t=0.5)
    menos = wl.erlang_a_intervals(LAM, MU, TH, [c - 1 for c in r.servers], t=0.5)
    for f_ok, f_menos in zip(r.evaluation.intervals, menos.intervals):
        assert f_ok["p_abandon"][0] <= 0.02 and f_ok["service_level"][0] >= 0.85
        assert f_menos["p_abandon"][0] > 0.02 or f_menos["service_level"][0] < 0.85


def test_dos_clases_por_intervalo_coincide_con_erlang_a_classes_servers_y_salta_clases_ausentes():
    tasas = [[0.5, 1.5], [0.0, 2.0], [1.0, 3.0]]
    mus, ths = [0.4, 0.25], [0.1, 1 / 3]
    r = wl.erlang_a_intervals_servers(tasas, mus, ths, max_abandon=[0.01, 0.05], method="exact")
    assert r.servers[0] == wl.erlang_a_classes_servers(tasas[0], mus, ths, max_abandon=[0.01, 0.05], method="exact").servers
    assert r.servers[2] == wl.erlang_a_classes_servers(tasas[2], mus, ths, max_abandon=[0.01, 0.05], method="exact").servers
    assert r.servers[1] == wl.erlang_a_servers(2.0, 0.25, 1 / 3, max_abandon=0.05).servers      # solo llega la clase 1: pesa su objetivo (0.05)


def test_dotacion_minima_por_intervalo_y_sin_llegadas_ni_objetivos_aplicables():
    r = wl.erlang_a_intervals_servers([0.0, 10.0, 0.0, 6.0], MU, TH, max_abandon=0.05, min_servers=[2, 0, 1, 0])
    assert r.servers[0] == 2 and r.servers[2] == 1 and r.servers[1] > 0 and r.servers[3] > 0
    piso = wl.erlang_a_intervals_servers([1.0, 10.0], MU, TH, max_abandon=0.05, min_servers=30)
    assert piso.servers == [30, 30]
    solo_clase1 = wl.erlang_a_intervals_servers([[2.0, 1.0], [0.0, 1.0]], 1.0, [0.2, 0.2], max_abandon=[None, 0.05], method="exact")
    assert solo_clase1.servers[0] == wl.erlang_a_classes_servers([2.0, 1.0], 1.0, [0.2, 0.2], max_abandon=[None, 0.05], method="exact").servers


def test_dotacion_con_la_funcion_de_t():
    r = wl.erlang_a_intervals_servers(lambda t: 8.0 + 4.0 * t, MU, TH, n_intervals=4, max_abandon=0.03)
    assert r.servers == wl.erlang_a_intervals_servers([10.0, 14.0, 18.0, 22.0], MU, TH, max_abandon=0.03).servers


# --- dotación para el día completo ---------------------------------------------------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def _una(lam_i, c_i, t):
    """Indicadores de un intervalo a mano con ``erlang_a`` (con memoria: la fuerza bruta repite los mismos pares)."""
    r = wl.erlang_a(lam_i, MU, TH, c_i)
    sl = wl.erlang_a_service_level(lam_i, MU, TH, c_i, t) if t is not None else None
    return r.params["P(abandono)"], r.params["P(esperar)"], sl


def _indicadores(lam, c, t=None):
    """Los del día como medias ponderadas por las llegadas, calculadas aquí y no con el código que se prueba."""
    datos = [_una(lam_i, c_i, t) for lam_i, c_i in zip(lam, c)]
    total = sum(lam)
    return {"p_abandon": sum(d[0] * lam_i for d, lam_i in zip(datos, lam)) / total, "p_wait": sum(d[1] * lam_i for d, lam_i in zip(datos, lam)) / total,
            "service_level": None if t is None else sum(d[2] * lam_i for d, lam_i in zip(datos, lam)) / total}


def test_dotacion_diaria_cumple_y_es_minima_en_el_sentido_de_no_poder_quitar_un_agente():
    r = wl.erlang_a_intervals_servers(LAM, MU, TH, max_abandon=0.02, objective="daily")
    assert r.objective == "daily" and r.evaluation.daily["p_abandon"] <= 0.02
    for i in range(len(LAM)):
        menos = list(r.servers)
        menos[i] -= 1
        assert _indicadores(LAM, menos)["p_abandon"] > 0.02


def test_dotacion_diaria_nunca_usa_mas_agentes_que_la_de_cada_intervalo():
    for ab in (0.01, 0.03, 0.08):
        por_intervalo = wl.erlang_a_intervals_servers(LAM, MU, TH, max_abandon=ab)
        diaria = wl.erlang_a_intervals_servers(LAM, MU, TH, max_abandon=ab, objective="daily")
        assert diaria.total_agent_intervals <= por_intervalo.total_agent_intervals
        assert diaria.evaluation.daily["p_abandon"] <= ab


@pytest.mark.parametrize("lam, ab", [([6.0, 10.0, 8.0], 0.03), ([4.0, 12.0, 7.0], 0.05), ([9.0, 3.0, 11.0], 0.02), ([5.0, 5.0, 14.0], 0.04)])
def test_dotacion_diaria_de_abandono_es_optima_contra_fuerza_bruta(lam, ab):
    r = wl.erlang_a_intervals_servers(lam, MU, TH, max_abandon=ab, objective="daily")
    assert _indicadores(tuple(lam), r.servers)["p_abandon"] <= ab
    mejor = min(sum(c) for c in itertools.product(range(1, 26), repeat=3) if _indicadores(tuple(lam), c)["p_abandon"] <= ab)
    assert r.total_agent_intervals == mejor


def test_dotacion_diaria_de_nivel_de_servicio_y_espera_cumple_y_no_se_puede_podar():
    kw = dict(min_service_level=0.85, t=0.5, max_wait_prob=0.45)
    r = wl.erlang_a_intervals_servers([6.0, 12.0, 9.0], MU, TH, objective="daily", **kw)
    d = r.evaluation.daily
    assert d["service_level"] >= 0.85 and d["p_wait"] <= 0.45
    for i in range(3):
        menos = list(r.servers)
        menos[i] -= 1
        dm = _indicadores([6.0, 12.0, 9.0], menos, t=0.5)
        assert dm["service_level"] < 0.85 or dm["p_wait"] > 0.45
    mejor = min(sum(c) for c in itertools.product(range(1, 22), repeat=3)
                if (lambda dd: dd["service_level"] >= 0.85 and dd["p_wait"] <= 0.45)(_indicadores([6.0, 12.0, 9.0], list(c), t=0.5)))
    assert r.total_agent_intervals <= mejor + 1                     # el análisis marginal puede perder un agente si el nivel de servicio no es convexo


def test_dotacion_diaria_con_dos_clases_cumple_objetivos_por_clase():
    tasas = [[0.2, 0.6], [0.4, 1.0]]
    mus, ths = [0.4, 0.25], [0.1, 1 / 3]
    r = wl.erlang_a_intervals_servers(tasas, mus, ths, max_abandon=[0.02, 0.06], objective="daily", method="exact")
    clases = r.evaluation.daily["classes"]
    assert clases[0]["p_abandon"] <= 0.02 and clases[1]["p_abandon"] <= 0.06
    tabla = {(i, c): [x["p_abandon"] for x in wl.erlang_a_classes(tasas[i], mus, ths, c).classes] for i in range(2) for c in range(1, 12)}

    def diario(c, k):                           # P(abandono) de la clase k en el día: media ponderada por sus llegadas, a mano
        return sum(tabla[(i, c[i])][k] * tasas[i][k] for i in range(2)) / sum(tasas[i][k] for i in range(2))
    mejor = min(sum(c) for c in itertools.product(range(1, 12), repeat=2) if diario(c, 0) <= 0.02 and diario(c, 1) <= 0.06)
    assert r.total_agent_intervals == mejor


def test_dotacion_diaria_respeta_el_minimo_y_las_inalcanzables():
    r = wl.erlang_a_intervals_servers([2.0, 20.0], MU, TH, max_abandon=0.5, objective="daily", min_servers=[6, 0])
    assert r.servers[0] >= 6
    with pytest.raises(ValueError, match="c_max"):
        wl.erlang_a_intervals_servers([20.0, 30.0], MU, TH, max_abandon=0.001, objective="daily", c_max=5)
    with pytest.raises(ValueError, match="c_max"):
        wl.erlang_a_intervals_servers([20.0, 30.0], MU, TH, max_abandon=0.001, c_max=5)


@pytest.mark.parametrize("kw, exc", [
    (dict(), ValueError), (dict(max_abandon=0.0), ValueError), (dict(max_abandon=1.0), ValueError), (dict(max_abandon=[0.1, 0.2]), ValueError),
    (dict(max_abandon="a"), TypeError), (dict(max_abandon=0.1, objective="mensual"), ValueError), (dict(max_abandon=0.1, objective=None), ValueError),
    (dict(max_wait_prob=1.5), ValueError), (dict(min_service_level=0.9), ValueError), (dict(min_service_level=0.9, t=-1.0), ValueError),
    (dict(max_abandon=0.1, min_servers=-1), ValueError), (dict(max_abandon=0.1, min_servers=[1, 2]), ValueError), (dict(max_abandon=0.1, min_servers=1.5), TypeError),
    (dict(max_abandon=0.1, c_max=0), ValueError), (dict(max_abandon=0.1, method="x"), ValueError),
])
def test_validacion_de_la_dotacion(kw, exc):
    with pytest.raises(exc):
        wl.erlang_a_intervals_servers(LAM, MU, TH, **kw)


def test_salida_de_la_dotacion_y_en_ingles():
    r = wl.erlang_a_intervals_servers(LAM, MU, TH, max_abandon=0.02, min_service_level=0.8, t=0.5)
    assert "Dotación mínima" in str(r) and len(r.to_frame()) == 4
    wl.set_language("en")
    try:
        assert "Minimum staffing" in str(r)
        with pytest.raises(ValueError, match="'objective' must be"):
            wl.erlang_a_intervals_servers(LAM, MU, TH, max_abandon=0.02, objective="x")
    finally:
        wl.set_language("es")


def test_sin_scipy_la_evaluacion_y_la_dotacion_no_lo_importan(monkeypatch):
    """``scipy`` se importa solo al planificar turnos: el resto de la biblioteca funciona sin él (importación perezosa)."""
    import sys
    asegurado = {k: v for k, v in sys.modules.items() if k == "scipy" or k.startswith("scipy.")}
    for k in asegurado:
        monkeypatch.delitem(sys.modules, k)
    monkeypatch.setitem(sys.modules, "scipy", None)
    r = wl.erlang_a_intervals_servers(LAM, MU, TH, max_abandon=0.05)
    assert len(r.servers) == 4
    with pytest.raises(ImportError):
        wl.plan_shifts([1, 1], shift_length=1)


def test_dotacion_pesa_los_intervalos_por_sus_llegadas():
    """Un intervalo con muchas llegadas pesa más en el objetivo diario que uno con pocas."""
    r = wl.erlang_a_intervals_servers([1.0, 40.0], MU, TH, max_abandon=0.05, objective="daily")
    peso_pico = np.array(r.evaluation.daily["p_abandon"])
    assert peso_pico <= 0.05
    assert r.servers[1] > r.servers[0]


@pytest.mark.parametrize("ab", [0.05, 0.2, 0.5])
def test_la_poda_deja_una_dotacion_diaria_sin_agentes_sobrantes_incluso_con_objetivos_laxos(ab):
    lam = [3.0, 25.0, 9.0]
    r = wl.erlang_a_intervals_servers(lam, MU, TH, max_abandon=ab, objective="daily")
    assert _indicadores(tuple(lam), r.servers)["p_abandon"] <= ab
    for i in range(3):
        if r.servers[i] > 0:
            menos = list(r.servers)
            menos[i] -= 1
            assert _indicadores(tuple(lam), tuple(menos))["p_abandon"] > ab
