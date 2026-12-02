"""walopy — Herramientas de investigación de operaciones para Python: colas, inventarios, scheduling, proyectos, confiabilidad, OEE y árboles de KPI."""
from __future__ import annotations

# Idioma de los textos
from ._i18n import get_language, language, set_language

# Advanced models
from .advanced import (
    BreakEvenMultiResult,
    BreakEvenResult,
    ErlangAClassesResult,
    ErlangAPriorityResult,
    ErlangASimulationResult,
    ErlangAStaffingResult,
    LineBalanceResult,
    PriorityQueueResult,
    SimulationResult,
    break_even,
    break_even_multi,
    break_even_sales,
    erlang_a,
    erlang_a_classes,
    erlang_a_classes_servers,
    erlang_a_classes_service_level,
    erlang_a_priority,
    erlang_a_priority_service_level,
    erlang_a_servers,
    erlang_a_service_level,
    erlang_b,
    line_balance,
    mm1_priority,
    mm1k,
    mmck,
    monte_carlo_erlang_a,
    monte_carlo_gg1,
    queue_length_pmf,
    sojourn_cdf,
    takt_time,
)

# Bottleneck
from .bottleneck import (
    BottleneckResult,
    StationResult,
    bottleneck_analysis,
)

# Fitting
from .fitting import (
    FitResult,
    fit_from_data,
)

# Inventory
# Inventory additions
from .inventory import (
    ABCResult,
    ABCXYZResult,
    ConstrainedMultiEOQResult,
    DiscreteReorderResult,
    EBQResult,
    EOQResult,
    ExchangeCurveResult,
    LotSizingResult,
    MRPResult,
    MultiItemResult,
    NewsvendorResult,
    QuantityDiscountResult,
    ReorderResult,
    RQPolicyResult,
    RSPolicyResult,
    SafetyStockCurveResult,
    XYZResult,
    abc_analysis,
    abc_xyz,
    ebq,
    ebq_multi,
    eoq,
    eoq_multi,
    eoq_multi_constrained,
    eoq_quantity_discount,
    exchange_curve,
    lot_for_lot,
    mrp,
    newsvendor,
    reorder_point,
    reorder_point_discrete,
    rq_policy,
    rs_policy,
    safety_stock_curve,
    silver_meal,
    wagner_whitin,
    xyz_analysis,
)

# KPI trees
from .kpi import (
    KPINode,
    oee_kpi_tree,
    roi_kpi_tree,
    throughput_kpi_tree,
)

# Network
from .network import (
    JacksonResult,
    LineStationResult,
    SerialLineResult,
    StationMetrics,
    jackson_network,
    serial_line,
)

# Operations
from .operations import (
    OEEResult,
    UnitCostResult,
    UtilizationResult,
    oee,
    unit_cost,
    utilization_efficiency,
)

# Project scheduling
from .project import (
    ActivityResult,
    ProjectResult,
    cpm,
    pert,
)

# Queuing
from .queuing import (
    QueueResult,
    cv2_erlang,
    cv2_gamma,
    cv2_lognormal,
    cv2_normal,
    cv2_triangular,
    cv2_uniform,
    cv2_weibull,
    departure_cv2,
    ggc,
    kingman,
    littles_law,
    md1,
    mg1,
    mm1,
    mmc,
)

# Reliability
from .reliability import (
    ReliabilityResult,
    WeibullResult,
    koon_system,
    mtbf_analysis,
    parallel_system,
    series_system,
    weibull_analysis,
)

# Scheduling
from .scheduling import (
    FlowShopResult,
    JobSchedule,
    NEHResult,
    ScheduleResult,
    johnson_flowshop,
    neh_flowshop,
    schedule_single,
)
from .solver import (
    OptimizeResult,
    SolverResult,
    batch_model,
    compare,
    optimize_servers,
    sensitivity,
    solve_lam,
    solve_mu,
    solve_servers,
)

# Solvers
from .staffing import (
    IntervalResult,
    IntervalSimulationResult,
    IntervalStaffingResult,
    ShiftPlanResult,
    ShiftServicePlanResult,
    erlang_a_intervals,
    erlang_a_intervals_servers,
    erlang_a_shift_plan,
    monte_carlo_erlang_a_intervals,
    plan_shifts,
)

__version__ = "0.6.1"  # fuente única de la versión; pyproject.toml la lee con [tool.setuptools.dynamic]

__all__ = [
    # idioma de los textos
    "set_language",
    "get_language",
    "language",
    # queuing
    "QueueResult",
    "littles_law",
    "mm1",
    "mmc",
    "md1",
    "kingman",
    "ggc",
    "departure_cv2",
    "mg1",
    "cv2_triangular",
    "cv2_uniform",
    "cv2_normal",
    "cv2_erlang",
    "cv2_gamma",
    "cv2_lognormal",
    "cv2_weibull",
    # operations
    "OEEResult",
    "UtilizationResult",
    "UnitCostResult",
    "oee",
    "utilization_efficiency",
    "unit_cost",
    # bottleneck
    "BottleneckResult",
    "StationResult",
    "bottleneck_analysis",
    # kpi
    "KPINode",
    "oee_kpi_tree",
    "throughput_kpi_tree",
    "roi_kpi_tree",
    # solver
    "SolverResult",
    "OptimizeResult",
    "solve_lam",
    "solve_mu",
    "solve_servers",
    "optimize_servers",
    "sensitivity",
    "batch_model",
    "compare",
    # advanced
    "SimulationResult",
    "LineBalanceResult",
    "BreakEvenResult",
    "ErlangAClassesResult",
    "ErlangAPriorityResult",
    "ErlangASimulationResult",
    "ErlangAStaffingResult",
    "BreakEvenMultiResult",
    "PriorityQueueResult",
    "erlang_a",
    "erlang_a_classes",
    "erlang_a_classes_servers",
    "erlang_a_classes_service_level",
    "erlang_a_priority",
    "erlang_a_priority_service_level",
    "erlang_a_servers",
    "erlang_a_service_level",
    "erlang_b",
    "mm1k",
    "mmck",
    "mm1_priority",
    "monte_carlo_erlang_a",
    "monte_carlo_gg1",
    "takt_time",
    "line_balance",
    "break_even",
    "break_even_multi",
    "break_even_sales",
    "queue_length_pmf",
    "sojourn_cdf",
    # fitting
    "FitResult",
    "fit_from_data",
    # inventory
    "EOQResult",
    "EBQResult",
    "MultiItemResult",
    "ConstrainedMultiEOQResult",
    "LotSizingResult",
    "QuantityDiscountResult",
    "DiscreteReorderResult",
    "ReorderResult",
    "NewsvendorResult",
    "eoq",
    "ebq",
    "eoq_multi",
    "ebq_multi",
    "eoq_multi_constrained",
    "lot_for_lot",
    "silver_meal",
    "eoq_quantity_discount",
    "reorder_point",
    "reorder_point_discrete",
    "newsvendor",
    # network
    "StationMetrics",
    "JacksonResult",
    "jackson_network",
    "serial_line",
    "SerialLineResult",
    "LineStationResult",
    # inventory additions
    "RQPolicyResult",
    "RSPolicyResult",
    "ExchangeCurveResult",
    "SafetyStockCurveResult",
    "ABCResult",
    "XYZResult",
    "ABCXYZResult",
    "MRPResult",
    "rq_policy",
    "rs_policy",
    "wagner_whitin",
    "exchange_curve",
    "safety_stock_curve",
    "abc_analysis",
    "xyz_analysis",
    "abc_xyz",
    "mrp",
    # staffing
    "IntervalResult",
    "IntervalStaffingResult",
    "IntervalSimulationResult",
    "ShiftPlanResult",
    "ShiftServicePlanResult",
    "erlang_a_intervals",
    "erlang_a_intervals_servers",
    "monte_carlo_erlang_a_intervals",
    "plan_shifts",
    "erlang_a_shift_plan",
    # scheduling
    "JobSchedule",
    "ScheduleResult",
    "FlowShopResult",
    "NEHResult",
    "schedule_single",
    "johnson_flowshop",
    "neh_flowshop",
    # reliability
    "ReliabilityResult",
    "WeibullResult",
    "mtbf_analysis",
    "series_system",
    "parallel_system",
    "koon_system",
    "weibull_analysis",
    # project
    "ActivityResult",
    "ProjectResult",
    "cpm",
    "pert",
]
