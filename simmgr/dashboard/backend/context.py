from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...config import configured_path, load_project_config, registry_path


@dataclass(frozen=True)
class DashboardContext:
    project_config: str | Path | None = None
    global_config: str | Path | None = None

    @property
    def config(self) -> dict[str, Any]:
        return load_project_config(self.project_config, self.global_config)

    @property
    def project_config_path(self) -> str:
        return self.config["_project_config_path"]

    def allowed_roots(self) -> list[Path]:
        config = self.config
        roots = [
            Path(config["project_root"]),
            configured_path(config, "manifests_dir"),
            configured_path(config, "plans_dir"),
            configured_path(config, "logs_dir"),
            configured_path(config, "resource_models_dir"),
            configured_path(config, "outputs_dir"),
            registry_path(config).parent,
        ]
        return [path.resolve() for path in roots]


def ensure_allowed_path(context: DashboardContext, path: str | Path) -> Path:
    candidate = Path(path).expanduser().resolve()
    for root in context.allowed_roots():
        if candidate == root or root in candidate.parents:
            return candidate
    raise ValueError(f"Path is outside dashboard-allowed project directories: {candidate}")
