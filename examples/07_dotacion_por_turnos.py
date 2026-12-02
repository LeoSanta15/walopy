"""Centro de contacto con demanda que cambia en el día: agentes por intervalo, turnos y comprobación por simulación.

Las llamadas por hora cambian durante la jornada (8:00 a 18:00, intervalos de 30 minutos). Cada agente atiende 15 llamadas por hora (4 minutos de media)
y quien espera abandona con una paciencia media de 5 minutos (12 por hora). Se calcula cuántos agentes hacen falta en cada intervalo, se cubre esa
curva con turnos de 4 y 8 horas con un descanso de 1 hora y se comprueba el resultado simulando el día, que sí arrastra la cola de un intervalo al siguiente.
"""
import walopy as wl

demanda = [120, 150, 180, 220, 260, 280, 300, 290, 260, 240, 220, 210, 230, 250, 270, 260, 220, 180, 150, 120]      # llamadas por hora
servicio, abandono, h = 15.0, 12.0, 0.5                    # por hora; intervalos de media hora
meta_espera = 30 / 3600                                    # 30 segundos, en horas

# 1) Agentes mínimos de cada intervalo: abandono ≤ 3 % y 80 % de las llamadas atendidas en ≤ 30 s.
por_intervalo = wl.erlang_a_intervals_servers(demanda, servicio, abandono, interval=h, max_abandon=0.03, min_service_level=0.8, t=meta_espera)
print("Agentes por intervalo :", por_intervalo.servers, f"(suma {por_intervalo.total_agent_intervals})")

# 2) Si los objetivos se exigen al día completo, se compensan los intervalos flojos con los holgados y se gasta menos.
del_dia = wl.erlang_a_intervals_servers(demanda, servicio, abandono, interval=h, max_abandon=0.03, min_service_level=0.8, t=meta_espera, objective="daily")
d = del_dia.evaluation.daily
print(f"Objetivo diario       : suma {del_dia.total_agent_intervals} (abandono {d['p_abandon']:.2%}, nivel de servicio {d['service_level']:.1%})")

# 3) Turnos de 4 y 8 horas (8 y 16 intervalos) con un descanso de 1 hora (2 intervalos) que puede empezar entre la 2.ª y la 3.ª hora del turno.
plan = wl.plan_shifts(por_intervalo, shift_length=[8, 16], break_window=(4, 6), break_length=2)
print(f"Plan de turnos        : {plan.total_agents} personas, costo {plan.total_cost:g} agentes × intervalo (sobran {sum(plan.surplus)})")
print(plan.to_frame().head(6).to_string(index=False))

# 3b) Turnos y servicio a la vez: solo se exige que el DÍA cumpla; un intervalo puede quedar por debajo de su requisito si otro lo compensa.
conjunto = wl.erlang_a_shift_plan(demanda, servicio, abandono, interval=h, max_abandon=0.03, min_service_level=0.8, t=meta_espera,
                                  shift_length=[8, 16], break_window=(4, 6), break_length=2)
print(f"Turnos + servicio a la vez: costo {conjunto.total_cost:g} frente a {conjunto.baseline.total_cost:g} del plan en dos pasos "
      f"(abandono del día {conjunto.evaluation.daily['p_abandon']:.2%}, nivel de servicio {conjunto.evaluation.daily['service_level']:.1%})")

# 4) El plan se evalúa dos veces: por intervalo (SIPP) y simulando días completos.
sipp = wl.erlang_a_intervals(demanda, servicio, abandono, plan.coverage, interval=h, t=meta_espera)
sim = wl.monte_carlo_erlang_a_intervals(demanda, servicio, abandono, plan.coverage, interval=h, t=meta_espera, n_replications=100, seed=1)
print(f"Abandono del día      : SIPP {sipp.daily['p_abandon']:.2%}; simulación {sim.daily['p_abandon']:.2%} ± {sim.daily['p_abandon_halfwidth']:.2%}")
print(f"Nivel de servicio     : SIPP {sipp.daily['service_level']:.1%}; simulación {sim.daily['service_level']:.1%} ± {sim.daily['service_level_halfwidth']:.1%}")

# Un pico brusco: con intervalos de 10 minutos, cuando la dotación baja tras el pico la cola que queda hace abandonar mucho más de lo que dice el SIPP.
pico = [120] * 3 + [360] * 3 + [120] * 4
h10 = 1 / 6
dot = wl.erlang_a_intervals_servers(pico, servicio, abandono, interval=h10, max_abandon=0.03)
real = wl.monte_carlo_erlang_a_intervals(pico, servicio, abandono, dot.servers, interval=h10, n_replications=300, seed=1)
print("\nPico brusco (intervalos de 10 min), agentes:", dot.servers)
print("Intervalo   abandono SIPP   abandono simulado")
for f, g in zip(dot.evaluation.intervals, real.intervals):
    print(f"{f['interval']:9d}   {f['p_abandon'][0]:12.1%}   {g['p_abandon']:10.1%} ± {g['p_abandon_halfwidth']:.1%}")
