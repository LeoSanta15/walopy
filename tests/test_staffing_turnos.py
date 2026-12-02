"""Cobertura con turnos (0.6.0): ``plan_shifts`` (programa entero con ``scipy.optimize.milp``).

Oráculo: la fuerza bruta. Con pocos turnos candidatos y requerimientos pequeños se enumeran todas las asignaciones de personas y se toma la de menor costo.
"""
import itertools
import types

import numpy as np
import pytest

import walopy as wl


def _cubre(n, inicio, largo, descansos=(), ciclico=False):
    """Intervalos que cubre un turno (sin sus descansos)."""
    return [(inicio + k) % n if ciclico else inicio + k for k in range(largo) if k not in descansos]


def _fuerza_bruta(req, cands, tope=None, max_total=None, penalizacion=None):
    """Mínimo costo sobre todas las asignaciones x_s ∈ [0, tope]; ``cands`` son (intervalos cubiertos, costo, máximo de personas)."""
    n = len(req)
    tope = tope if tope is not None else max(req)
    mejor = None
    rangos = [range(0, (min(tope, m) if m is not None else tope) + 1) for _, _, m in cands]
    for x in itertools.product(*rangos):
        if max_total is not None and sum(x) > max_total:
            continue
        cub = [0] * n
        for xs, (cover, _, _) in zip(x, cands):
            for i in cover:
                cub[i] += xs
        falta = sum(max(0, r - c) for r, c in zip(req, cub))
        if falta and penalizacion is None:
            continue
        costo = sum(xs * c for xs, (_, c, _) in zip(x, cands)) + (penalizacion * falta if penalizacion is not None else 0.0)
        if mejor is None or costo < mejor:
            mejor = costo
    return mejor


def _recalcula(r, n, ciclico=False):
    """Cobertura y costo reconstruidos solo a partir de los turnos que devuelve el plan."""
    cub = [0] * n
    for s in r.shifts:
        for i in _cubre(n, s["start"], s["length"], s["breaks"], ciclico):
            cub[i] += s["agents"]
    return cub


@pytest.mark.parametrize("semilla", range(25))
def test_turnos_explicitos_aleatorios_coinciden_con_la_fuerza_bruta(semilla):
    rng = np.random.default_rng(semilla)
    n = int(rng.integers(5, 9))
    k = int(rng.integers(3, 6))
    turnos = []
    for _ in range(k):
        largo = int(rng.integers(2, 5))
        turnos.append((int(rng.integers(0, n - largo + 1)), largo))
    req = [int(x) for x in rng.integers(0, 3, n)]
    cands = [(_cubre(n, s, largo), float(largo), None) for s, largo in turnos]
    esperado = _fuerza_bruta(req, cands)
    if esperado is None:
        with pytest.raises(ValueError):
            wl.plan_shifts(req, shifts=turnos)
        return
    r = wl.plan_shifts(req, shifts=turnos)
    assert r.status == "optimal" and r.total_cost == pytest.approx(esperado)
    assert r.coverage == _recalcula(r, n) and all(c >= q for c, q in zip(r.coverage, req))
    assert r.surplus == [c - q if c > q else 0 for c, q in zip(r.coverage, req)] and sum(r.shortfall) == 0
    assert r.total_agents == sum(s["agents"] for s in r.shifts)


def test_turnos_generados_con_descanso_fijo_coinciden_con_la_fuerza_bruta():
    req = [2, 3, 3, 2, 3, 3, 2]
    r = wl.plan_shifts(req, shift_length=3, breaks=[1])                    # cubre los offsets 0 y 2 de cada turno
    cands = [(_cubre(7, s, 3, (1,)), 2.0, None) for s in range(5)]
    assert r.total_cost == pytest.approx(_fuerza_bruta(req, cands))
    assert all(s["breaks"] == [1] for s in r.shifts) and r.coverage == _recalcula(r, 7)


def test_descanso_flexible_y_descansos_pagados():
    req = [1, 2, 2, 2, 1, 1]
    flex = wl.plan_shifts(req, shift_length=4, break_window=(1, 2), starts=[0, 1, 2])
    cands = [(_cubre(6, s, 4, (b,)), 3.0, None) for s in (0, 1, 2) for b in (1, 2)]
    assert flex.total_cost == pytest.approx(_fuerza_bruta(req, cands))
    pagado = wl.plan_shifts(req, shift_length=4, break_window=(1, 2), starts=[0, 1, 2], paid_breaks=True)
    cands_p = [(_cubre(6, s, 4, (b,)), 4.0, None) for s in (0, 1, 2) for b in (1, 2)]
    assert pagado.total_cost == pytest.approx(_fuerza_bruta(req, cands_p))
    assert pagado.total_cost > flex.total_cost
    largo2 = wl.plan_shifts([1, 0, 0, 1], shift_length=4, break_window=(1, 1), break_length=2)       # el descanso de 2 intervalos empieza en el offset 1
    assert largo2.shifts[0]["breaks"] == [1, 2] and largo2.coverage == [1, 0, 0, 1] and largo2.total_cost == 2.0
    with pytest.raises(ValueError, match="intervalo 1"):                                              # con ese descanso nadie cubre los intervalos 1 y 2
        wl.plan_shifts([1, 1, 1, 1], shift_length=4, break_window=(1, 1), break_length=2)


def test_turnos_ciclicos_cruzan_el_final_del_dia():
    req = [2, 0, 0, 0, 0, 2]
    r = wl.plan_shifts(req, shift_length=3, cyclic=True)
    cands = [(_cubre(6, s, 3, (), True), 3.0, None) for s in range(6)]
    assert r.total_cost == pytest.approx(_fuerza_bruta(req, cands)) and r.coverage == _recalcula(r, 6, True)
    assert r.total_agents == 2 and r.shifts[0]["start"] in (4, 5)           # los dos turnos que dan la vuelta cubren los intervalos 5 y 0
    with pytest.raises(ValueError):
        wl.plan_shifts(req, shift_length=3, starts=[5])                       # sin ciclo no cabe


def test_costo_fijo_prefiere_menos_turnos_mas_largos():
    req = [1, 1, 1, 1, 1, 1]
    sin = wl.plan_shifts(req, shift_length=[3, 6])
    con = wl.plan_shifts(req, shift_length=[3, 6], fixed_cost=10.0)
    assert sin.total_cost == pytest.approx(6.0)
    assert con.total_agents == 1 and con.total_cost == pytest.approx(16.0) and con.shifts[0]["length"] == 6


def test_diccionarios_con_costo_maximo_y_nombre():
    req = [2, 2, 2, 2]
    turnos = [{"start": 0, "length": 4, "cost": 10.0, "max": 1, "name": "mañana"}, {"start": 0, "length": 2, "cost": 3.0}, {"start": 2, "length": 2, "cost": 3.0}]
    r = wl.plan_shifts(req, shifts=turnos)
    esperado = _fuerza_bruta(req, [(_cubre(4, 0, 4), 10.0, 1), (_cubre(4, 0, 2), 3.0, None), (_cubre(4, 2, 2), 3.0, None)])
    assert r.total_cost == pytest.approx(esperado)
    assert {s["name"] for s in r.shifts} <= {"mañana", "turno 1", "turno 2"}


def test_limites_de_personas_y_faltantes_con_penalizacion():
    req = [2, 3, 3, 2]
    turnos = [(0, 2), (1, 2), (2, 2)]
    cands = [(_cubre(4, s, 2), 2.0, None) for s, _ in turnos]
    libre = wl.plan_shifts(req, shifts=turnos)
    assert libre.total_agents == 4 or libre.total_cost == pytest.approx(_fuerza_bruta(req, cands))
    acotado = wl.plan_shifts(req, shifts=turnos, max_agents=4, shortfall_penalty=5.0)
    assert acotado.total_cost == pytest.approx(_fuerza_bruta(req, cands, max_total=4, penalizacion=5.0))
    assert acotado.total_agents <= 4
    blando = wl.plan_shifts(req, shifts=turnos, max_agents=3, shortfall_penalty=0.5)
    assert blando.total_cost == pytest.approx(_fuerza_bruta(req, cands, max_total=3, penalizacion=0.5)) and sum(blando.shortfall) > 0
    assert blando.total_cost == pytest.approx(sum(s["cost"] * s["agents"] for s in blando.shifts) + 0.5 * sum(blando.shortfall))
    duro = wl.plan_shifts(req, shifts=turnos, shortfall_penalty=1000.0)
    assert sum(duro.shortfall) == 0 and duro.total_cost == pytest.approx(libre.total_cost)
    por_turno = wl.plan_shifts([1, 1, 1, 1], shifts=[(0, 2), (2, 2)], max_per_shift=1)
    assert por_turno.total_agents == 2


def test_infactibles_y_sin_turno_que_cubra():
    with pytest.raises(ValueError, match="max_agents|restricciones"):
        wl.plan_shifts([3, 3], shifts=[(0, 2)], max_agents=2)
    with pytest.raises(ValueError, match="max_agents|restricciones"):
        wl.plan_shifts([3, 3], shifts=[(0, 2)], max_per_shift=2)
    with pytest.raises(ValueError, match="intervalo 2"):
        wl.plan_shifts([1, 1, 1, 1], shifts=[(0, 2)])
    r = wl.plan_shifts([1, 1, 1, 1], shifts=[(0, 2)], shortfall_penalty=2.0)           # con penalización, el hueco se acepta
    assert r.shortfall == [0, 0, 1, 1] and r.total_cost == pytest.approx(2.0 + 4.0)


def test_sin_requerimientos_el_plan_esta_vacio():
    r = wl.plan_shifts([0, 0, 0], shift_length=2)
    assert r.shifts == [] and r.total_agents == 0 and r.total_cost == 0.0 and r.coverage == [0, 0, 0]
    assert "0 personas" in str(r)


def test_acepta_el_resultado_de_la_dotacion_y_las_tablas():
    dot = wl.erlang_a_intervals_servers([6.0, 9.0, 12.0, 9.0, 6.0, 4.0], 1.0, 0.2, max_abandon=0.05)
    r = wl.plan_shifts(dot, shift_length=3, starts=[0, 1, 2, 3])
    assert all(c >= q for c, q in zip(r.coverage, dot.servers))
    df, cob = r.to_frame(), r.coverage_frame()
    assert list(df.columns)[:3] == ["Turno", "Inicio del turno", "Duración"] and df["Personas"].sum() == r.total_agents
    assert list(cob["Requeridos"]) == dot.servers and list(cob["Cubiertos"]) == r.coverage
    assert "Plan de turnos" in str(r)
    wl.set_language("en")
    try:
        assert "Shift plan" in str(r) and "Shortfall" in list(r.coverage_frame().columns)
    finally:
        wl.set_language("es")


def test_limite_de_tiempo_devuelve_la_mejor_solucion_con_aviso(monkeypatch):
    import scipy.optimize

    def falso(c, constraints, integrality, bounds, options):
        assert options["time_limit"] == 5.0
        return types.SimpleNamespace(x=np.array(bounds.ub, dtype=float), status=1)
    monkeypatch.setattr(scipy.optimize, "milp", falso)
    with pytest.warns(RuntimeWarning, match="tiempo"):
        r = wl.plan_shifts([1, 1], shifts=[(0, 2)], time_limit=5.0)
    assert r.status == "time_limit" and r.coverage == [1, 1]
    monkeypatch.setattr(scipy.optimize, "milp", lambda *a, **k: types.SimpleNamespace(x=None, status=1))
    with pytest.raises(ValueError, match="tiempo"):
        wl.plan_shifts([1, 1], shifts=[(0, 2)], time_limit=5.0)


@pytest.mark.parametrize("kw, exc", [
    (dict(), ValueError), (dict(shifts=[]), ValueError), (dict(shift_length=0), ValueError), (dict(shift_length=-1), ValueError), (dict(shift_length=2.5), TypeError),
    (dict(shift_length=True), TypeError), (dict(shift_length="a"), TypeError), (dict(shift_length=9), ValueError), (dict(shift_length=[]), ValueError),
    (dict(shifts=[(0, 5)]), ValueError), (dict(shifts=[(4, 1)]), ValueError), (dict(shifts=[(-1, 2)]), ValueError), (dict(shifts=[(0,)]), TypeError),
    (dict(shifts=["ab"]), TypeError), (dict(shifts="ab"), TypeError), (dict(shifts=[{"start": 0}]), TypeError), (dict(shifts=[{"start": 0, "length": 2, "breaks": [2]}]), ValueError),
    (dict(shifts=[{"start": 0, "length": 2, "cost": -1.0}]), ValueError), (dict(shifts=[{"start": 0, "length": 2, "max": -1}]), ValueError),
    (dict(shift_length=2, starts=[9]), ValueError), (dict(shift_length=2, starts=[-1]), ValueError), (dict(shift_length=2, starts="a"), TypeError),
    (dict(shift_length=2, breaks=[5]), ValueError), (dict(shift_length=2, break_window=(2, 1)), ValueError), (dict(shift_length=2, break_window=(1,)), TypeError),
    (dict(shift_length=2, break_window="ab"), TypeError), (dict(shift_length=2, break_length=0), ValueError), (dict(shift_length=2, cyclic=1), TypeError),
    (dict(shift_length=2, paid_breaks="si"), TypeError), (dict(shift_length=2, fixed_cost=-1.0), ValueError), (dict(shift_length=2, cost_per_interval=float("nan")), ValueError),
    (dict(shift_length=2, max_per_shift=-1), ValueError), (dict(shift_length=2, max_agents=1.5), TypeError), (dict(shift_length=2, shortfall_penalty=0.0), ValueError),
    (dict(shift_length=2, time_limit=-1.0), ValueError), (dict(shift_length=2, break_window=(5, 6)), ValueError),
])
def test_validacion_de_los_turnos(kw, exc):
    with pytest.raises(exc):
        wl.plan_shifts([1, 1, 1, 1], **kw)


@pytest.mark.parametrize("req", ["abc", 5, None, [], [1, -1], [1.5, 2], [True, 1], {"a": 1}])
def test_validacion_de_los_requeridos(req):
    with pytest.raises((ValueError, TypeError)):
        wl.plan_shifts(req, shift_length=1)


def test_demasiados_turnos_candidatos(monkeypatch):
    import walopy.staffing as st
    monkeypatch.setattr(st, "MAX_TURNOS", 3)
    with pytest.raises(ValueError, match="turnos candidatos"):
        wl.plan_shifts([1] * 6, shift_length=2)


def test_entre_los_planes_de_igual_costo_elige_el_de_menos_personas():
    turnos = [{"start": 0, "length": 4, "cost": 4.0}, {"start": 0, "length": 2, "cost": 2.0}, {"start": 2, "length": 2, "cost": 2.0}]
    r = wl.plan_shifts([1, 1, 1, 1], shifts=turnos)
    assert r.total_cost == pytest.approx(4.0) and r.total_agents == 1 and r.shifts[0]["length"] == 4
    otro = wl.plan_shifts([1, 1, 1, 1], shifts=[{"start": 0, "length": 4, "cost": 5.0}] + turnos[1:])
    assert otro.total_cost == pytest.approx(4.0) and otro.total_agents == 2
