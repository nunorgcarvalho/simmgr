from __future__ import annotations

from simmgr.mini_yaml import load_yaml


def test_list_item_with_nested_mapping_keeps_child_under_item_key(tmp_path) -> None:
    path = tmp_path / "spec.yaml"
    path.write_text(
        """
simulation_sets:
  - grid:
      param1:
        - 1
        - 2
      param2:
        - 0
        - 0.5
""",
        encoding="utf-8",
    )
    data = load_yaml(path)
    assert data["simulation_sets"][0] == {"grid": {"param1": [1, 2], "param2": [0, 0.5]}}
