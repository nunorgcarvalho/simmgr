"""The standard N_eff record of a result row (``simmgr.neff/1``).

popstatgensim and falconer compute every effective sample size (N_eff, in trio-equivalent units;
decision D-0084, ``notes/fam_impute/neff_design.md`` section 6) and a tool writes the numbers into
its measurement records. simmgr does no N_eff arithmetic. This module only *finds* such a block in
a record, checks its shape, and re-keys it into one flat record that every consumer (the progress
site, tables, notebooks) reads the same way. Nothing is computed: values are copied, a number that
is not finite becomes ``None``, and a block of an unknown shape is skipped.

Where a block is found (first match wins), in the record a tool wrote:

* ``record["neff"]``,
* ``record["provenance"]["neff"]`` (the rows of an estimator quantity),
* ``record["diagnostics"]["neff"]``.

Two block shapes are recognized, told apart by their keys:

``gwas``  a GWAS summary of one trait (``neff_summary`` of popstatgensim's ``gwas_arrays`` and
          ``TrioSumStats``): has ``design`` and ``median``.
``rdr``   an RDR variance-component N_eff under the null (``diagnostics["neff"]`` of
          popstatgensim's ``rdr``): has ``ncomp`` (``neff`` is absent when ``available`` is false).

The standard record (every key always present; ``None`` where the layer below gave nothing)::

    {"schema": "simmgr.neff/1",
     "kind": "gwas" | "rdr",
     "record_id": "...",              # the id of the record that carried the block, if it has one
     "unit": "trio",                  # N_eff counts unrelated trios (Tan's unit is neff_dir_tan)
     "estimator": "pooled_m1" | "sibdiff" | "population" | ...,
     "design": "trio" | "sib_difference" | "population" | None,    # gwas only
     "r": 0.0,                        # sibling residual correlation of the design values (gwas)
     "N": ..., "Theta": ...,          # probands, and the sum of theta_perp over them
     "available": true, "reason": None,
     # gwas: median over sites (the headline, D-0084 choice 4); None where the design has no such effect
     "neff_dir": ..., "neff_ntc": ..., "neff_pop": ..., "neff_dir_pred": ..., "neff_dir_tan": ...,
     "harmonic_mean": {"neff_dir": ..., ...},   # the same columns, harmonic mean over sites
     "n_sites": ..., "pred": {"delta": ..., "alpha": ..., "beta": ...},
     "ratio": ...,                    # realized median over a-priori direct N_eff
     "qc_flag": ...,                  # the ratio is off by more than 10% (decided by the tool)
     # rdr: variance components under the null (v_p leads)
     "neff_v_o": ..., "neff_v_p": ..., "neff_c": ...,
     "model": "null", "ncomp": 3, "source": "a priori from theta_perp" | "falconer.rdr.fit",
     "estimable": {...}, "labels": {...},
     "log": "N_eff (trio units) direct ..."}      # the tool's one-line summary, verbatim

:func:`attach_neff` adds the record to a result row as ``row["neff"]`` (only when a block is found),
so ``simmgr export-results`` rows without N_eff are unchanged.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

NEFF_SCHEMA = "simmgr.neff/1"

#: Per-site columns of a GWAS summary, in the order of ``neff_design.md`` section 6.
GWAS_COLUMNS = ("neff_dir", "neff_ntc", "neff_pop", "neff_dir_pred", "neff_dir_tan")
#: RDR variance components and the standard record's key for each.
RDR_KEYS = {"v_o": "neff_v_o", "v_p": "neff_v_p", "c": "neff_c"}

_PLACES = (("neff",), ("provenance", "neff"), ("diagnostics", "neff"))


def _num(x: Any) -> Any:
    """A number copied as is; non-finite floats (NaN, infinities) as None; other types unchanged."""
    if isinstance(x, bool):
        return x
    if isinstance(x, (int, float)):
        return x if math.isfinite(x) else None
    return x


def _clean(x: Any) -> Any:
    """``x`` with every non-finite number replaced by None (dicts and lists recursed)."""
    if isinstance(x, Mapping):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return _num(x)


def find_block(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The N_eff block a tool put in ``record`` (module docstring), or None."""
    for path in _PLACES:
        node: Any = record
        for key in path:
            node = node.get(key) if isinstance(node, Mapping) else None
        if isinstance(node, Mapping):
            return node
    return None


def _blank() -> dict[str, Any]:
    """Every key of the standard record, None (or empty), so records of both kinds have one column set."""
    out: dict[str, Any] = {"kind": None, "unit": None, "estimator": None, "design": None, "r": None, "N": None,
                           "Theta": None, "available": None, "reason": None}
    out.update({col: None for col in GWAS_COLUMNS})
    out.update(harmonic_mean={col: None for col in GWAS_COLUMNS}, n_sites=None, pred={}, ratio=None, qc_flag=None)
    out.update({key: None for key in RDR_KEYS.values()})
    out.update(model=None, ncomp=None, source=None, estimable={}, labels={}, log=None)
    return out


def _gwas(block: Mapping[str, Any]) -> dict[str, Any]:
    median = block["median"] if isinstance(block["median"], Mapping) else {}
    harmonic = block.get("harmonic_mean")
    harmonic = harmonic if isinstance(harmonic, Mapping) else {}
    out = _blank()
    out.update(kind="gwas", unit=block.get("unit"), estimator=block.get("estimator"), design=block.get("design"),
               r=_num(block.get("r")), N=_num(block.get("N")), Theta=_num(block.get("Theta")), available=True)
    for col in GWAS_COLUMNS:
        out[col] = _num(median.get(col))
    out["harmonic_mean"] = {col: _num(harmonic.get(col)) for col in GWAS_COLUMNS}
    out["n_sites"] = _num(block.get("n_sites"))
    out["pred"] = _clean(block.get("pred") or {})
    out["ratio"] = _num(block.get("ratio"))
    out["qc_flag"] = block.get("qc_flag")
    out["log"] = block.get("log")
    return out


def _rdr(block: Mapping[str, Any]) -> dict[str, Any]:
    comps = block.get("neff") if isinstance(block.get("neff"), Mapping) else {}
    out = _blank()
    out.update(kind="rdr", unit=block.get("unit"), N=_num(block.get("N")), Theta=_num(block.get("Theta")),
               available=bool(block.get("available")), reason=block.get("reason"))
    for comp, key in RDR_KEYS.items():
        v = comps.get(comp)
        out[key] = _num(v["neff"] if isinstance(v, Mapping) else v)
    out["model"] = block.get("model")
    out["ncomp"] = block.get("ncomp")
    out["source"] = block.get("source")
    out["estimable"] = _clean(block.get("estimable") or {})
    out["labels"] = _clean(block.get("labels") or {})
    out["log"] = block.get("log")
    return out


def neff_record(record: Mapping[str, Any]) -> dict[str, Any] | None:
    """The standard N_eff record (``simmgr.neff/1``) of a result record, or None when it carries no
    recognizable N_eff block. Values are copied from the block, never computed."""
    block = find_block(record)
    if block is None:
        return None
    if "design" in block and "median" in block:
        body = _gwas(block)
    elif "ncomp" in block:
        body = _rdr(block)
        prov = record.get("provenance")
        if isinstance(prov, Mapping) and isinstance(prov.get("estimator"), str):
            body["estimator"] = prov["estimator"]
    else:
        return None
    rid = record.get("id")
    return {"schema": NEFF_SCHEMA, "record_id": rid if isinstance(rid, str) else None, **body}


def attach_neff(row: dict[str, Any]) -> bool:
    """Add ``row["neff"]`` (the standard record) to a result row whose record carries N_eff; return
    whether it did. The row's ``record`` is left untouched."""
    rec = row.get("record")
    got = neff_record(rec) if isinstance(rec, Mapping) else None
    if got is None:
        return False
    row["neff"] = got
    return True
