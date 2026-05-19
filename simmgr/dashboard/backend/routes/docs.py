from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException

router = APIRouter()


def docs_root() -> Path:
    return Path(__file__).resolve().parents[4] / "docs"


@router.get("/project-docs")
def docs():
    root = docs_root()
    return {
        "rows": [
            {"name": path.name, "path": str(path), "size_bytes": path.stat().st_size}
            for path in sorted(root.glob("*.md"))
        ]
    }


@router.get("/project-docs/{doc_name}")
def doc_detail(doc_name: str):
    root = docs_root().resolve()
    path = (root / doc_name).resolve()
    if root not in path.parents or path.suffix.lower() != ".md" or not path.exists():
        raise HTTPException(status_code=404, detail=f"Doc not found: {doc_name}")
    return {"name": path.name, "markdown": path.read_text(encoding="utf-8", errors="replace")}
