"""Simulación del día con demanda y agentes que cambian por intervalo (0.6.0): ``monte_carlo_erlang_a_intervals``.

Oráculos independientes: con demanda y agentes constantes (en régimen periódico) debe dar lo de ``erlang_a`` y ``erlang_a_classes``; una simulación de eventos
escrita aparte (generador ``random``, abandonos y cambios de dotación como eventos explícitos) para una demanda y una dotación que varían; con intervalos largos
frente a la duración del servicio, el enfoque SIPP; y los casos límite (sin agentes, sin llegadas).
"""
import heapq
import math
import random

import numpy as np
import pytest

import walopy as wl
from walopy.staffing import _ic, _razon, _replica_dia

MU, TH = 1.0, 0.2


def _cerca(x, hw, ref, k=3.0, extra=0.0):
    assert abs(x - ref) <= k * hw + extra, f"{x} ± {hw} vs {ref}"


# --- régimen constante: debe coincidir con los modelos estacionarios --------------------------------------------------------------------------------------

def test_demanda_y_agentes_constantes_coinciden_con_erlang_a():
    ref = wl.erlang_a(10.0, MU, TH, 12)
    r = wl.monte_carlo_erlang_a_intervals([10.0] * 6, MU, TH, 12, n_replications=300, warm_days=1, seed=4, t=0.5)
    d = r.daily
    _cerca(d["p_abandon"], d["p_abandon_halfwidth"], ref.params["P(abandono)"])
    _cerca(d["p_wait"], d["p_wait_halfwidth"], ref.params["P(esperar)"])
    _cerca(d["service_level"], d["service_level_halfwidth"], wl.erlang_a_service_level(10.0, MU, TH, 12, 0.5))
    _cerca(d["Wq"], d["wq_halfwidth"], ref.Wq)
    assert d["arrivals"] == pytest.approx(60.0, rel=0.03)


def test_dos_clases_constantes_coinciden_con_erlang_a_classes():
    lams, mus, ths = [0.6, 1.4], [0.4, 0.25], [0.1, 1 / 3]
    ref = wl.erlang_a_classes(lams, mus, ths, 8)
    r = wl.monte_carlo_erlang_a_intervals([lams] * 8, mus, ths, 8, interval=4.0, n_replications=200, warm_days=1, seed=6)
    for k in range(2):
        c = r.daily["classes"][k]
        _cerca(c["p_abandon"], c["p_abandon_halfwidth"], ref.classes[k]["p_abandon"])
    assert r.daily["classes"][0]["p_abandon"] < r.daily["classes"][1]["p_abandon"]          # la clase de mayor prioridad abandona menos


# --- contra una simulación de eventos escrita aparte -----------------------------------------------------------------------------------------------------

def _dia_referencia(tasas, h, servidores, mus, ths, rng):
    """Un día con eventos explícitos: llegadas por intervalo (Poisson con tasa constante: se reinicia el reloj en cada frontera), cambios de dotación, salidas y
    vencimiento de la paciencia; las colas por clase en orden de llegada. Devuelve por intervalo y clase: llegadas, abandonos y espera total."""
    n, k_clases = tasas.shape
    ev: list = []
    cnt = [0]

    def push(t, tipo, a=None, b=None):
        cnt[0] += 1
        heapq.heappush(ev, (t, cnt[0], tipo, a, b))
    for i in range(n):
        push(i * h, "cap", servidores[i])
        for k in range(k_clases):
            if tasas[i, k] > 0:
                t = i * h + rng.expovariate(tasas[i, k])
                while t < (i + 1) * h:
                    push(t, "llega", i, k)
                    t += rng.expovariate(tasas[i, k])
    cap, ocupados = 0, 0
    colas = [dict() for _ in range(k_clases)]
    datos = {}
    nid = 0
    out = np.zeros((3, n, k_clases))               # llegadas, abandonos, espera

    def arranca(t, k, ident):
        nonlocal ocupados
        ocupados += 1
        push(t + rng.expovariate(mus[k]), "sale")

    def sirve_siguiente(t):
        for k in range(k_clases):
            if colas[k]:
                ident = next(iter(colas[k]))
                llego = colas[k].pop(ident)
                out[2, datos[ident][0], k] += t - llego
                arranca(t, k, ident)
                return True
        return False

    while ev:
        t, _, tipo, a, b = heapq.heappop(ev)
        if tipo == "cap":
            cap = a
            while ocupados < cap and sirve_siguiente(t):
                pass
        elif tipo == "llega":
            nid += 1
            datos[nid] = (a, b)
            out[0, a, b] += 1
            if ocupados < cap:
                arranca(t, b, nid)
            else:
                colas[b][nid] = t
                push(t + rng.expovariate(ths[b]), "vence", nid, b)
        elif tipo == "sale":
            ocupados -= 1
            if ocupados < cap:
                sirve_siguiente(t)
        else:
            if a in colas[b]:
                llego = colas[b].pop(a)
                out[1, datos[a][0], b] += 1
                out[2, datos[a][0], b] += t - llego
    return out


def test_demanda_y_dotacion_que_cambian_coinciden_con_la_simulacion_de_referencia():
    tasas = np.array([[3.0], [8.0], [14.0], [9.0], [4.0], [12.0]])        # picos y bajadas bruscas de dotación
    servidores = [4, 9, 14, 9, 3, 12]
    h = 1.0
    sim = wl.monte_carlo_erlang_a_intervals(tasas, MU, TH, servidores, interval=h, n_replications=250, seed=11)
    rng = random.Random(2026)
    dias = [_dia_referencia(tasas, h, servidores, [MU], [TH], rng) for _ in range(250)]
    arr = np.array([d[0, :, 0] for d in dias])
    aband = np.array([d[1, :, 0] for d in dias])
    esp = np.array([d[2, :, 0] for d in dias])
    for i in range(6):
        pab_ref, hw_ref = _ic(_razon(aband[:, i], arr[:, i]))
        wq_ref, hw_wq_ref = _ic(_razon(esp[:, i], arr[:, i]))
        f = sim.intervals[i]
        assert abs(f["p_abandon"] - pab_ref) <= 2.5 * math.hypot(f["p_abandon_halfwidth"], hw_ref) + 2e-3, i
        assert abs(f["Wq"] - wq_ref) <= 2.5 * math.hypot(f["wq_halfwidth"], hw_wq_ref) + 2e-3, i
    pab_dia, hw_dia = _ic(_razon(aband.sum(axis=1), arr.sum(axis=1)))
    assert abs(sim.daily["p_abandon"] - pab_dia) <= 2.5 * math.hypot(sim.daily["p_abandon_halfwidth"], hw_dia) + 1e-3


def test_dos_clases_que_cambian_coinciden_con_la_simulacion_de_referencia():
    tasas = np.array([[0.5, 1.0], [1.5, 3.0], [0.4, 0.8]])
    servidores = [3, 7, 2]
    mus, ths = [0.6, 0.5], [0.15, 0.4]
    sim = wl.monte_carlo_erlang_a_intervals(tasas, mus, ths, servidores, interval=3.0, n_replications=300, seed=3)
    rng = random.Random(77)
    dias = [_dia_referencia(tasas, 3.0, servidores, mus, ths, rng) for _ in range(300)]
    for k in range(2):
        arr = np.array([d[0, :, k].sum() for d in dias])
        ab = np.array([d[1, :, k].sum() for d in dias])
        ref, hw_ref = _ic(_razon(ab, arr))
        c = sim.daily["classes"][k]
        assert abs(c["p_abandon"] - ref) <= 2.5 * math.hypot(c["p_abandon_halfwidth"], hw_ref) + 2e-3, k


# --- el arrastre de la cola entre intervalos ----------------------------------------------------------------------------------------------------------

def test_tras_un_pico_el_abandono_real_supera_al_sipp_y_con_intervalos_largos_coinciden():
    lam, c = [8.0, 20.0, 10.0, 10.0], [11, 23, 13, 13]
    sipp = wl.erlang_a_intervals(lam, MU, TH, c)
    sim = wl.monte_carlo_erlang_a_intervals(lam, MU, TH, c, n_replications=400, seed=5)
    assert sim.intervals[2]["Wq"] > sipp.intervals[2]["p_wait"] * 0.0 + 0.01                              # tras el pico hay espera por la cola arrastrada
    assert sim.intervals[2]["p_abandon"] > 1.5 * sipp.intervals[2]["p_abandon"][0]                         # y más abandono que el SIPP
    largos = wl.monte_carlo_erlang_a_intervals(lam, MU, TH, c, interval=60.0, n_replications=60, seed=5)   # 60 duraciones de servicio por intervalo: casi estacionario
    ref = wl.erlang_a_intervals(lam, MU, TH, c, interval=60.0)
    for f, g in zip(largos.intervals, ref.intervals):
        _cerca(f["p_abandon"], f["p_abandon_halfwidth"], g["p_abandon"][0], k=3.0, extra=0.003)


def test_al_bajar_los_agentes_quien_esta_en_servicio_termina_su_llamada():
    """Servicio muy largo y se pasa de 50 a 0 agentes: nadie en cola en el primer intervalo; quienes llegan después esperan y abandonan."""
    r = wl.monte_carlo_erlang_a_intervals([3.0, 5.0], 0.01, 0.05, [50, 0], interval=0.5, n_replications=80, seed=2)
    assert r.intervals[0]["p_wait"] == 0.0 and r.intervals[0]["p_abandon"] == 0.0
    assert r.intervals[1]["p_abandon"] == pytest.approx(1.0) and r.intervals[1]["p_wait"] == pytest.approx(1.0)


def test_sin_agentes_todos_abandonan_y_esperan_su_paciencia():
    r = wl.monte_carlo_erlang_a_intervals([20.0] * 3, MU, 0.5, 0, interval=2.0, n_replications=100, seed=8, t=1.0)
    assert r.daily["p_abandon"] == 1.0 and r.daily["p_wait"] == 1.0 and r.daily["service_level"] == 0.0
    _cerca(r.daily["Wq"], r.daily["wq_halfwidth"], 1.0 / 0.5)                                              # espera la paciencia: media 1/θ


def test_la_dotacion_se_alcanza_en_la_frontera_y_los_intervalos_sin_llegadas_no_tienen_indicadores():
    r = wl.monte_carlo_erlang_a_intervals([0.0, 6.0, 0.0], MU, TH, [3, 4, 3], n_replications=30, seed=1)
    assert math.isnan(r.intervals[0]["p_abandon"]) and r.intervals[0]["arrivals"] == 0.0 and not math.isnan(r.intervals[1]["p_abandon"])
    assert r.daily["arrivals"] == pytest.approx(6.0, rel=0.3) and not math.isnan(r.daily["p_abandon"])


def test_llegadas_por_intervalo_siguen_la_tasa():
    tasas = [4.0, 16.0, 9.0]
    r = wl.monte_carlo_erlang_a_intervals(tasas, MU, TH, [6, 20, 12], interval=2.0, n_replications=400, seed=9)
    for f, lam in zip(r.intervals, tasas):
        assert f["arrivals"] == pytest.approx(lam * 2.0, abs=4.0 * math.sqrt(lam * 2.0 / 400))


def test_arrancar_vacio_o_en_regimen_periodico():
    """Con una demanda que empieza muy alta, empezar con el sistema vacío da menos espera en el primer intervalo que el régimen periódico (la cola de ayer)."""
    lam, c = [30.0, 6.0, 6.0], [20, 8, 8]
    vacio = wl.monte_carlo_erlang_a_intervals(lam, MU, TH, c, n_replications=200, seed=1, warm_days=0)
    periodico = wl.monte_carlo_erlang_a_intervals(lam, MU, TH, c, n_replications=200, seed=1, warm_days=1)
    assert vacio.intervals[0]["Wq"] < periodico.intervals[0]["Wq"]


def test_reproducible_con_semilla_y_distintos_con_semillas_distintas():
    kw = dict(n_replications=20)
    a = wl.monte_carlo_erlang_a_intervals([8.0, 12.0], MU, TH, [9, 13], seed=3, **kw)
    b = wl.monte_carlo_erlang_a_intervals([8.0, 12.0], MU, TH, [9, 13], seed=3, **kw)
    c = wl.monte_carlo_erlang_a_intervals([8.0, 12.0], MU, TH, [9, 13], seed=4, **kw)
    assert a.daily["p_abandon"] == b.daily["p_abandon"] and a.daily["p_abandon"] != c.daily["p_abandon"]


def test_servicio_y_paciencia_generales_y_demanda_con_funcion():
    kw = dict(n_replications=400, seed=2, warm_days=1)
    expo = wl.monte_carlo_erlang_a_intervals(lambda t: 9.0, MU, TH, 10, n_intervals=8, **kw)
    det = wl.monte_carlo_erlang_a_intervals(lambda t: 9.0, MU, TH, 10, n_intervals=8, service="deterministic", **kw)
    pac = wl.monte_carlo_erlang_a_intervals(lambda t: 9.0, MU, TH, 10, n_intervals=8, patience="deterministic", **kw)
    assert det.daily["p_abandon"] < expo.daily["p_abandon"] - det.daily["p_abandon_halfwidth"] and pac.daily["p_abandon"] < expo.daily["p_abandon"] / 4
    assert det.service == [("deterministic", 0.0)] and "deterministic" in str(det)


def test_la_funcion_de_replica_cuenta_a_quien_llega_en_su_intervalo():
    out = _replica_dia(np.array([[5.0], [5.0]]), 1.0, [3, 3], [1.0], [1.0], np.random.default_rng(0), 1, 0.5, [("exponential", 1.0)], [("exponential", 1.0)])
    assert out["n"].shape == (2, 1) and out["nivel"].shape == (2, 1) and out["esperan"].shape == (2,)
    assert np.all(out["abandonos"] <= out["n"]) and np.all(out["nivel"] <= out["n"] - out["abandonos"] + 1e-9)


def test_salida_tabla_y_texto():
    r = wl.monte_carlo_erlang_a_intervals([[1.0, 2.0]] * 2, [1.0, 0.8], [0.2, 0.3], 4, n_replications=10, seed=1, t=0.5, service=[("lognormal", 2.0), None])
    df = r.to_frame()
    assert len(df) == 2 and "± P(abandono)" in df.columns and "Nivel de servicio" in df.columns
    texto = str(r)
    assert "Simulación de 2 intervalos" in texto and "clase 1" in texto and "lognormal(CV²=2)" in texto
    wl.set_language("en")
    try:
        assert "Simulation of 2 intervals" in str(r) and "± P(wait)" in list(r.to_frame().columns)
    finally:
        wl.set_language("es")


@pytest.mark.parametrize("kw, exc", [
    (dict(n_replications=1), ValueError), (dict(n_replications=0), ValueError), (dict(n_replications=2.5), TypeError),
    (dict(warm_days=-1), ValueError), (dict(warm_days=31), ValueError), (dict(warm_days=1.5), TypeError), (dict(warm_days=True), TypeError),
    (dict(seed=-1), ValueError), (dict(seed=1.5), TypeError), (dict(seed=True), TypeError),
    (dict(servers=[1, 2]), ValueError), (dict(servers=[1.0, 2.0, 3.0]), TypeError), (dict(servers=[-1, 2, 3]), ValueError),
    (dict(t=-1.0), ValueError), (dict(service="poisson"), ValueError), (dict(patience=("gamma", -1.0)), ValueError), (dict(service=[None, None]), ValueError),
])
def test_validacion_de_la_simulacion(kw, exc):
    base = dict(servers=[5, 5, 5], n_replications=4)
    base.update(kw)
    with pytest.raises(exc):
        wl.monte_carlo_erlang_a_intervals([4.0, 5.0, 6.0], MU, TH, **base)


def test_demasiadas_llegadas_esperadas(monkeypatch):
    import walopy.staffing as st
    monkeypatch.setattr(st, "MAX_CLIENTES_TOTAL", 100)
    with pytest.raises(ValueError, match="llegadas"):
        wl.monte_carlo_erlang_a_intervals([10.0, 10.0], MU, TH, 5, n_replications=20)


def test_el_semiancho_es_el_de_la_t_de_student():
    from scipy import stats
    v = np.array([0.02, 0.05, 0.03, 0.04, 0.01, 0.06])
    media, hw = _ic(v)
    assert media == pytest.approx(v.mean())
    assert hw == pytest.approx(stats.t.ppf(0.975, 5) * v.std(ddof=1) / math.sqrt(6), rel=1e-4)
    m2, hw2 = _ic(np.array([0.1, np.nan, 0.3, np.nan]))                       # las réplicas sin llegadas no cuentan
    assert m2 == pytest.approx(0.2) and hw2 == pytest.approx(stats.t.ppf(0.975, 1) * np.std([0.1, 0.3], ddof=1) / math.sqrt(2), rel=1e-4)
    assert math.isnan(_ic(np.array([0.5, np.nan]))[1]) and all(math.isnan(x) for x in _ic(np.array([np.nan, np.nan])))
