"""JITJAT Core v2.0.0 Public API."""

__version__ = "2.0.0"
__author__ = "Stephen Soos"

from .bootstrap import configure_connection, init_substrate_schema
from .elastic_cortex import (
    MICHELANGELO_MAX_CHARS,
    MICHELANGELO_MAX_TOKENS,
    CapsuleBudgetError,
    ElasticJitJatCortex,
    FacultyManifest,
    clamp_to_michelangelo,
    estimate_tokens,
)
from .engine import JitJatEngine, JitJatEngineError
from .plasticity import (
    compute_bayesian_oja_weight,
    compute_elastic_jat_budget,
    get_forbidden_pathways,
    record_outcome,
)
from .swat_bus import SwatBusController, SwatIntegrityError, SwatKVMapper
from .transducer import SkillTransducer, TransducerError

__all__ = [
    "__version__",
    "__author__",
    "CapsuleBudgetError",
    "ElasticJitJatCortex",
    "FacultyManifest",
    "JitJatEngine",
    "JitJatEngineError",
    "MICHELANGELO_MAX_CHARS",
    "MICHELANGELO_MAX_TOKENS",
    "SkillTransducer",
    "SwatBusController",
    "SwatIntegrityError",
    "SwatKVMapper",
    "TransducerError",
    "clamp_to_michelangelo",
    "compute_bayesian_oja_weight",
    "compute_elastic_jat_budget",
    "configure_connection",
    "estimate_tokens",
    "get_forbidden_pathways",
    "init_substrate_schema",
    "record_outcome",
]
