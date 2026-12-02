# Instalación

```bash
pip install walopy
```

Requiere Python ≥ 3.9. Dependencias: `numpy`, `pandas`, `scipy`, `matplotlib` y `plotly`. `scipy` solo se usa en `plan_shifts` (programa entero de los turnos) y se importa al llamarlo.

Para desarrollo:

```bash
pip install -e ".[dev,release,docs]"   # desde un clon del repositorio
```
