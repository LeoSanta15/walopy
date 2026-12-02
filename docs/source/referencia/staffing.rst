Dotación con demanda variable (staffing)
========================================

Módulo ``walopy.staffing``. Todos los símbolos se importan también desde ``walopy``. Evaluación por intervalo (SIPP), dotación por intervalo o para el día,
cobertura con turnos (programa entero con ``scipy.optimize.milp``) y simulación del día.

Funciones
---------

.. autofunction:: walopy.erlang_a_intervals

.. autofunction:: walopy.erlang_a_intervals_servers

.. autofunction:: walopy.plan_shifts

.. autofunction:: walopy.erlang_a_shift_plan

.. autofunction:: walopy.monte_carlo_erlang_a_intervals

Clases de resultado
-------------------

.. autoclass:: walopy.IntervalResult
   :members:

.. autoclass:: walopy.IntervalStaffingResult
   :members:

.. autoclass:: walopy.ShiftPlanResult
   :members:

.. autoclass:: walopy.ShiftServicePlanResult
   :members:

.. autoclass:: walopy.IntervalSimulationResult
   :members:
