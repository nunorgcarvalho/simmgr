from __future__ import annotations

import hashlib
import re


def stable_hash(text: str, length: int = 16) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def param_set_id(params_json: str) -> str:
    return stable_hash(params_json)


def run_id(param_set_id: str, replicate: int) -> str:
    return f"{param_set_id}_r{replicate}"


def attempt_id(run_id: str, attempt: int) -> str:
    return f"{run_id}_a{attempt}"


def deterministic_seed(project_seed: int, run_id_value: str) -> int:
    digest = hashlib.sha256(f"{project_seed}:{run_id_value}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


# --- Two-level identity (population stage / trait stage) --------------------------
#
# A trait run is identified by BOTH its population and its trait params, so that many
# trait runs can share ONE saved population. Changing a trait param changes the trait
# run id (and trait seed) but NOT the population id (or population seed), so the
# population is never regenerated. Changing a population param changes the population id
# and cascades to every trait run over it.
#
#   population_id  = "pop_" + hash(population_params_json)
#   trait_run_id   = "{population_id}_t_{hash(trait_params_json)}_r{replicate}"
#
# The population id is kept as a visible prefix of the trait run id so trait runs can be
# grouped by population at a glance (glob "pop_<hash>_*") and the population dir recovered
# from a trait run id alone. Hex hashes contain no 'r'/'t', so the "_t_"/"_r" separators
# are unambiguous.

POPULATION_PREFIX = "pop_"
TRAIT_PREFIX = "t_"

_TRAIT_RUN_ID_RE = re.compile(
    r"^(?P<population_id>pop_[0-9a-f]+)_(?P<trait_param_set_id>t_[0-9a-f]+)_r(?P<replicate>\d+)$"
)


def population_id(population_params_json: str) -> str:
    return POPULATION_PREFIX + stable_hash(population_params_json)


def trait_param_set_id(trait_params_json: str) -> str:
    return TRAIT_PREFIX + stable_hash(trait_params_json)


def trait_run_id(population_id_value: str, trait_param_set_id_value: str, replicate: int) -> str:
    return f"{population_id_value}_{trait_param_set_id_value}_r{replicate}"


def parse_trait_run_id(trait_run_id_value: str) -> tuple[str, str, int]:
    match = _TRAIT_RUN_ID_RE.match(trait_run_id_value)
    if match is None:
        raise ValueError(f"Not a well-formed trait run id: {trait_run_id_value!r}")
    return match["population_id"], match["trait_param_set_id"], int(match["replicate"])


def population_seed(project_seed: int, population_id_value: str) -> int:
    return deterministic_seed(project_seed, population_id_value)


def trait_seed(project_seed: int, trait_run_id_value: str) -> int:
    return deterministic_seed(project_seed, trait_run_id_value)

