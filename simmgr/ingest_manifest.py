from __future__ import annotations

import json
from pathlib import Path

from .canonical import canonical_digest, parse_params_json
from .config import configured_path, load_project_config, registry_path
from .flat import FLAT_TOOL, flat_node
from .nodestore import store_nodes
from .registry import add_sheet, add_study, connect, transaction, update_metadata
from .time_utils import utc_now
from .tsv import read_tsv


def resolve_manifest(config: dict, manifest: str | Path | None) -> Path:
    manifests_dir = configured_path(config, "manifests_dir")
    if manifest in (None, "latest"):
        manifests = sorted(manifests_dir.glob("manifest_*.tsv"))
        if not manifests:
            raise SystemExit("No manifests found")
        return manifests[-1]
    path = Path(manifest)
    if not path.is_absolute():
        candidate = manifests_dir / path
        if candidate.exists():
            return candidate
        if not path.name.endswith(".tsv"):
            candidate = manifests_dir / f"{path.name}.tsv"
            if candidate.exists():
                return candidate
    return path.expanduser().resolve()


def ingest_manifest(
    project_config: str | Path | None = None,
    manifest: str | Path | None = None,
    global_config: str | Path | None = None,
) -> dict[str, int | str]:
    """Register a manifest: one flat node per run, one sheet for the manifest, one study per run.

    The manifest is the sheet (``sheet_id`` is the manifest id), a simulation set is the
    study's collection path, and each run is a study whose single node (role ``run``) is
    the flat node. Re-ingesting overlapping manifests re-uses nodes and records membership.
    """
    config = load_project_config(project_config, global_config)
    manifest_path = resolve_manifest(config, manifest)
    data = read_tsv(manifest_path)
    if not data:
        raise SystemExit(f"Manifest has no rows: {manifest_path}")
    manifest_id = data[0]["manifest_id"]
    now = utc_now()
    nodes = []
    for item in data:
        node = flat_node(parse_params_json(item["params_json"]), int(item["replicate"]))
        if node.id != item["node_id"]:
            raise SystemExit(f"Manifest row {item['node_id']} does not match its content (identity {node.id}); rebuild the manifest")
        nodes.append((item, node))
    first = data[0]
    sheet = {
        "manifest_id": manifest_id,
        "manifest_path": str(manifest_path),
        "spec_path": first.get("spec_path"),
        "spec_hash": first.get("spec_hash"),
        "simmgr_version": first.get("simmgr_version"),
        "created_at": first.get("created_at"),
        "row_count": len(data),
        "notes": first.get("notes", ""),
    }
    with connect(registry_path(config)) as conn:
        new_ids = store_nodes(conn, configured_path(config, "nodes_dir"), FLAT_TOOL, [node for _, node in nodes])
        with transaction(conn):
            add_sheet(conn, manifest_id, FLAT_TOOL, sheet, name=manifest_id, source_path=str(manifest_path), now=now)
            for item, node in nodes:
                add_study(
                    conn,
                    f"{manifest_id}:{node.id}",
                    manifest_id,
                    item["simulation_set_name"],
                    json.loads(item["params_json"]),
                    {"run": int(item["replicate"])},
                    canonical_digest(node.spec),
                    {"run": node.id},
                    now=now,
                )
            update_metadata(conn)
    return {"manifest_id": manifest_id, "row_count": len(data), "new_run_count": len(new_ids)}
