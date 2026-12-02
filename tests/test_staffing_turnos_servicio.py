"""Turnos con el objetivo de servicio del día a la vez (0.6.1): ``erlang_a_shift_plan``.

Oráculos independientes: la fuerza bruta (todas las asignaciones de personas a los turnos, con los indicadores de cada intervalo calculados con ``erlang_a``),
el caso de turnos de un solo intervalo, que debe dar la dotación diaria de ``erlang_a_intervals_servers``, y el plan en dos pasos (``plan_shifts`` sobre la
dotación por intervalo), que nunca puede costar menos.
"""
import functools
import itertools

import numpy as np
import pytest

import walopy as wl

MU, TH = 1.0, 0.2


@functools.lru_cache(maxsize=None)
def _una(lam_i, c_i, t):
    """Indicadores de un intervalo a mano con ``erlang_a`` (0 agentes: todo abandona)."""
    if c_i == 0:
        return 1.0, 1.0, 0.0
    r = wl.erlang_a(lam_i, MU, TH, c_i)
    sl = wl.erlang_a_service_level(lam_i, MU, TH, c_i, t) if t is not None else None
    return r.params["P(abandono)"], r.params["P(esperar)"], sl


def _dia(lam, cob, t=None):
    """Indicadores del día como medias ponderadas por las llegadas (intervalo de duración 1), a mano."""
    datos = [_una(lam_i, c_i, t) for lam_i, c_i in zip(lam, cob)]
    total = sum(lam)
    return {"p_abandon": sum(d[0] * lam_i for d, lam_i in zip(datos, lam)) / total, "p_wait": sum(d[1] * lam_i for d, lam_i in zip(datos, lam)) / total,
            "service_level": None if t is None else sum(d[2] * lam_i for d, lam_i in zip(datos, lam)) / total}


def _cubre(n, inicio, largo, descansos=()):
    return [inicio + k for k in range(largo) if k not in descansos]


def _fuerza_bruta(lam, turnos, cumple, tope=14, t=None):
    """Menor costo sobre todas las asignaciones de 0 a ``tope`` personas a cada turno que cumplen ``cumple`` (a mano)."""
    n = len(lam)
    mejor = None
    for x in itertools.product(range(tope + 1), repeat=len(turnos)):
        cob = [0] * n
        for xs, (cover, _) in zip(x, turnos):
            for i in cover:
                cob[i] += xs
        costo = sum(xs * c for xs, (_, c) in zip(x, turnos))
        if (mejor is None or costo < mejor) and cumple(_dia(lam, cob, t)):
            mejor = costo
    return mejor


@pytest.mark.parametrize("semilla", range(12))
def test_coincide_con_la_fuerza_bruta_con_objetivo_de_abandono_del_dia(semilla):
    rng = np.random.default_rng(semilla)
    n = 5
    lam = [float(x) for x in rng.integers(2, 9, n)]
    turnos = []
    for _ in range(4):
        largo = int(rng.integers(2, 4))
        inicio = int(rng.integers(0, n - largo + 1))
        turnos.append((inicio, largo))
    turnos += [(0, 2), (3, 2)]
    turnos = list(dict.fromkeys(turnos))[:4]
    ab = float(rng.choice([0.03, 0.06, 0.1]))
    cands = [(_cubre(n, s, largo), float(largo)) for s, largo in turnos]
    esperado = _fuerza_bruta(lam, cands, lambda d: d["p_abandon"] <= ab, tope=10)
    if esperado is None:
        with pytest.raises(ValueError):
            wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=ab, shifts=turnos)
        return
    r = wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=ab, shifts=turnos)
    assert r.total_cost == pytest.approx(esperado)
    assert _dia(lam, r.coverage)["p_abandon"] <= ab + 1e-12 and r.evaluation.daily["p_abandon"] == pytest.approx(_dia(lam, r.coverage)["p_abandon"])
    if r.baseline is not None:
        assert r.total_cost <= r.baseline.total_cost + 1e-9


def test_coincide_con_la_fuerza_bruta_con_nivel_de_servicio_y_probabilidad_de_esperar():
    lam = [6.0, 10.0, 8.0, 4.0]
    turnos = [(0, 2), (1, 2), (2, 2), (3, 1)]
    cands = [(_cubre(4, s, largo), float(largo)) for s, largo in turnos]
    t = 0.25
    esperado = _fuerza_bruta(lam, cands, lambda d: d["service_level"] >= 0.85 and d["p_wait"] <= 0.5, tope=12, t=t)
    r = wl.erlang_a_shift_plan(lam, MU, TH, min_service_level=0.85, t=t, max_wait_prob=0.5, shifts=turnos)
    assert r.total_cost == pytest.approx(esperado)
    d = r.evaluation.daily
    assert d["service_level"] >= 0.85 and d["p_wait"] <= 0.5


def test_con_turnos_de_un_intervalo_da_la_dotacion_diaria():
    lam = [4.0, 12.0, 7.0, 9.0]
    diaria = wl.erlang_a_intervals_servers(lam, MU, TH, max_abandon=0.04, objective="daily")
    r = wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=0.04, shifts=[(i, 1) for i in range(4)])
    assert r.total_cost == pytest.approx(diaria.total_agent_intervals) and r.total_agents == diaria.total_agent_intervals
    assert r.coverage == diaria.servers or sum(r.coverage) == sum(diaria.servers)


def test_nunca_cuesta_mas_que_el_plan_en_dos_pasos_y_a_veces_menos():
    lam = [3.0, 7.0, 12.0, 12.0, 8.0, 4.0]
    kw = dict(shift_length=3, break_window=(1, 1))
    ahorros = []
    for ab in (0.02, 0.05, 0.1):
        r = wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=ab, **kw)
        dos_pasos = wl.plan_shifts(wl.erlang_a_intervals_servers(lam, MU, TH, max_abandon=ab), **kw)
        assert r.baseline is not None and r.baseline.total_cost == pytest.approx(dos_pasos.total_cost)
        assert r.total_cost <= dos_pasos.total_cost + 1e-9
        assert r.evaluation.daily["p_abandon"] <= ab
        ahorros.append(dos_pasos.total_cost - r.total_cost)
    assert max(ahorros) > 0                                                     # con objetivos laxos el día compensa intervalos flojos con holgados


def test_la_cobertura_puede_quedar_bajo_el_requisito_de_un_intervalo_si_el_dia_cumple():
    lam = [3.0, 7.0, 12.0, 12.0, 8.0, 4.0]
    r = wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=0.1, shift_length=3, break_window=(1, 1))
    assert sum(r.shortfall) > 0 or sum(r.surplus) > 0
    assert r.shortfall == [max(0, q - c) for q, c in zip(r.required, r.coverage)] and r.surplus == [max(0, c - q) for q, c in zip(r.required, r.coverage)]
    assert r.required == wl.erlang_a_intervals_servers(lam, MU, TH, max_abandon=0.1).servers


def test_cobertura_minima_demanda_sin_llegadas_y_dos_clases():
    lam = [5.0, 0.0, 6.0, 5.0]
    r = wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=0.05, shifts=[(0, 2), (2, 2)], min_servers=[0, 12, 0, 0])
    assert r.coverage[1] >= 12 and r.total_agents >= 12 and r.evaluation.intervals[1]["p_wait"] != r.evaluation.intervals[1]["p_wait"]       # NaN: sin llegadas
    tasas = [[0.2, 0.6], [0.4, 1.0], [0.3, 0.8]]
    mus, ths = [0.4, 0.25], [0.1, 1 / 3]
    d = wl.erlang_a_shift_plan(tasas, mus, ths, max_abandon=[0.03, 0.08], shifts=[(0, 2), (1, 2), (2, 1)], method="exact")
    cl = d.evaluation.daily["classes"]
    assert cl[0]["p_abandon"] <= 0.03 and cl[1]["p_abandon"] <= 0.08
    # fuerza bruta de dos clases con los indicadores de erlang_a_classes
    tabla = {(i, c): [x["p_abandon"] for x in wl.erlang_a_classes(tasas[i], mus, ths, c).classes] for i in range(3) for c in range(1, 12)}

    def diario(cob, k):
        return sum(tabla[(i, cob[i])][k] * tasas[i][k] for i in range(3) if cob[i] > 0) / sum(tasas[i][k] for i in range(3))
    mejor = None
    for x in itertools.product(range(7), repeat=3):
        cob = [x[0], x[0] + x[1], x[1] + x[2]]
        if min(cob) < 1 or max(cob) > 11:
            continue
        costo = 2 * x[0] + 2 * x[1] + x[2]
        if (mejor is None or costo < mejor) and diario(cob, 0) <= 0.03 and diario(cob, 1) <= 0.08:
            mejor = costo
    assert d.total_cost == pytest.approx(mejor)


def test_baseline_no_existe_si_el_plan_en_dos_pasos_es_infactible_y_el_del_dia_si():
    lam = [3.0, 7.0, 12.0, 12.0, 8.0, 4.0]
    unitarios = [(i, 1) for i in range(6)]
    libre = wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=0.1, shifts=unitarios)
    assert libre.baseline is not None and libre.total_agents < libre.baseline.total_agents
    r = wl.erlang_a_shift_plan(lam, MU, TH, max_abandon=0.1, shifts=unitarios, max_agents=libre.total_agents)       # menos personas que la suma de requisitos
    assert r.baseline is None and r.evaluation.daily["p_abandon"] <= 0.1 and r.total_agents <= libre.total_agents
    assert "ahorra" not in str(r) and "ahorra" in str(libre)


def test_infactible_si_los_objetivos_del_dia_no_se_alcanzan_con_los_turnos_y_limites():
    with pytest.raises(ValueError, match="restricciones"):
        wl.erlang_a_shift_plan([10.0, 10.0], MU, TH, max_abandon=0.01, shifts=[(0, 2)], max_agents=3)
    with pytest.raises(ValueError, match="c_max"):
        wl.erlang_a_shift_plan([20.0, 30.0], MU, TH, max_abandon=0.001, shifts=[(0, 2)], c_max=5)
    with pytest.raises(ValueError, match="variables"):
        import walopy.staffing as st
        mp = pytest.MonkeyPatch()
        mp.setattr(st, "MAX_BINARIAS", 5)
        try:
            wl.erlang_a_shift_plan([8.0, 9.0], MU, TH, max_abandon=0.05, shifts=[(0, 2)])
        finally:
            mp.undo()


def test_salida_tablas_texto_e_ingles():
    r = wl.erlang_a_shift_plan([3.0, 7.0, 12.0, 12.0, 8.0, 4.0], MU, TH, max_abandon=0.1, min_service_level=0.7, t=0.5, shift_length=3, break_window=(1, 1))
    texto = str(r)
    assert "Plan de turnos" in texto and "Día: P(esperar)" in texto and "nivel de servicio" in texto
    assert list(r.coverage_frame()["Requeridos"]) == r.required and len(r.to_frame()) == len(r.shifts)
    wl.set_language("en")
    try:
        assert "Shift plan" in str(r) and "Day: P(wait)" in str(r)
    finally:
        wl.set_language("es")


@pytest.mark.parametrize("kw, exc", [
    (dict(), ValueError), (dict(max_abandon=0.0), ValueError), (dict(max_abandon=[0.1, 0.1]), ValueError), (dict(max_abandon="a"), TypeError),
    (dict(max_abandon=0.1, min_service_level=0.9), ValueError), (dict(max_abandon=0.1, min_servers=-1), ValueError), (dict(max_abandon=0.1, min_servers=[1]), ValueError),
    (dict(max_abandon=0.1, method="x"), ValueError), (dict(max_abandon=0.1, c_max=0), ValueError), (dict(max_abandon=0.1, shifts=[]), ValueError),
    (dict(max_abandon=0.1, shifts=[(0, 9)]), ValueError), (dict(max_abandon=0.1, shift_length=0), ValueError), (dict(max_abandon=0.1, cyclic=1), TypeError),
    (dict(max_abandon=0.1, max_agents=-1), ValueError), (dict(max_abandon=0.1, time_limit=0.0), ValueError), (dict(max_abandon=0.1, n_replications=0), ValueError),
])
def test_validacion(kw, exc):
    kw.setdefault("shifts", [(0, 2)])
    with pytest.raises(exc):
        wl.erlang_a_shift_plan([5.0, 6.0, 5.0], MU, TH, **kw)


def test_sin_turnos_candidatos_falla():
    with pytest.raises(ValueError, match="turnos candidatos"):
        wl.erlang_a_shift_plan([5.0, 6.0], MU, TH, max_abandon=0.1)
