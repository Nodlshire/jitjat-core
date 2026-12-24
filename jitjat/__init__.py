"""JITJAT Core v2.1.1 Public API."""

__version__ = "2.1.1"
__author__ = "Stephen Soos"

from .bootstrap import configure_connection, init_substrate_schema
from .bridges import (
    CrewAIJitJatMiddleware,
    HermesJitJatBridge,
    LangGraphJitJatRetriever,
)
from .elastic_cortex import (
    MICHELANGELO_MAX_CHARS,
    MICHELANGELO_MAX_TOKENS,
    CapsuleBudgetError,
    ElasticJitJatCortex,
    FacultyManifest,
    clamp_to_michelangelo,
    estimate_tokens,
)
from .engine import JitJatEngine, JitJatEngineError, compute_fademem_weight
from .plasticity import (
    close_cached_connections,
    compute_bayesian_oja_weight,
    compute_elastic_jat_budget,
    get_forbidden_pathways,
    record_outcome,
)
from .qubo import HAS_NUMPY, pack_capsule_type_aware_qubo, pack_nodes_for_capsule
from .swat_bus import SwatBusController, SwatIntegrityError, SwatKVMapper
from .transducer import SkillTransducer, TransducerError

__all__ = [
    "__version__",
    "__author__",
    "CapsuleBudgetError",
    "CrewAIJitJatMiddleware",
    "ElasticJitJatCortex",
    "FacultyManifest",
    "HAS_NUMPY",
    "HermesJitJatBridge",
    "JitJatEngine",
    "JitJatEngineError",
    "LangGraphJitJatRetriever",
    "MICHELANGELO_MAX_CHARS",
    "MICHELANGELO_MAX_TOKENS",
    "SkillTransducer",
    "SwatBusController",
    "SwatIntegrityError",
    "SwatKVMapper",
    "TransducerError",
    "clamp_to_michelangelo",
    "close_cached_connections",
    "compute_bayesian_oja_weight",
    "compute_elastic_jat_budget",
    "compute_fademem_weight",
    "configure_connection",
    "estimate_tokens",
    "get_forbidden_pathways",
    "init_substrate_schema",
    "pack_capsule_type_aware_qubo",
    "pack_nodes_for_capsule",
    "record_outcome",
]
