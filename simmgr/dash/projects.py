"""The projects the dashboard lists, each opened read-only (design 7.2, 8.1).

Projects come from the projects file (:func:`simmgr.sidecars.load_projects_file`) or are given
directly. A :class:`Project` never writes: the registry is opened with
:func:`simmgr.registry.connect_readonly` in short connections, and the fact tables are rebuilt
only when the registry's fingerprint changes. A registry older than schema 3 is listed as "old
format, not readable" and nothing more.

The fingerprint (design 5) is the registry file's size and modification time, the newest plan
directory and the newest group log; the page polls it to know whether to reload. The overlay is
recomputed when the fingerprint or Slurm's answers change, at most once per
``OVERLAY_MIN_SECONDS``.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .. import sidecars as sc
from ..config import configured_path, load_project_config, registry_path
from ..registry import connect_readonly
from .facts import Facts, View, registry_key
from .overlay import compute as compute_overlay
from .slurmwatch import SlurmWatch

OVERLAY_MIN_SECONDS = 30.0


class ProjectUnreadable(RuntimeError):
    """The project cannot be opened (no config, no registry, an old registry)."""


def _iso_mtime(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc).replace(microsecond=0).isoformat()
    except OSError:
        return None


def _newest(directory: Path, suffix: str = "") -> tuple[str, int]:
    """Name and mtime (ns) of the newest entry of a directory (by mtime), cheaply."""
    best = ("", 0)
    try:
        with os.scandir(directory) as it:
            for entry in it:
                if suffix and not entry.name.endswith(suffix):
                    continue
                try:
                    m = entry.stat().st_mtime_ns
                except OSError:
                    continue
                if m > best[1] or (m == best[1] and entry.name > best[0]):
                    best = (entry.name, m)
    except OSError:
        pass
    return best


class Project:
    """One project, opened read-only, with its sidecars, facts and overlay cached."""

    def __init__(self, entry: sc.ProjectEntry, slurm: SlurmWatch | None = None, live: bool = True):
        self.entry = entry
        self.id = entry.id
        self.root = entry.root
        self.slurm = slurm
        self.live_enabled = live
        self._lock = threading.RLock()
        self._config: dict[str, Any] | None = None
        self._facts: Facts | None = None
        self._facts_key: Any = None
        self._sidecars: sc.Sidecars | None = None
        self._sidecars_key: Any = None
        self._overlay = None
        self._overlay_key: Any = None
        self._overlay_at: float | None = None
        self._view: View | None = None
        self._view_key: Any = None
        self.unit_cache: dict = {}

    # --- configuration, registry, sidecars --------------------------------------------------------

    @property
    def config(self) -> dict[str, Any]:
        if self._config is None:
            try:
                self._config = load_project_config(self.entry.config)
            except (OSError, KeyError, TypeError, ValueError, SystemExit) as exc:
                raise ProjectUnreadable(f"cannot read the project config {self.entry.config}: {exc}") from exc
        return self._config

    @property
    def config_path(self) -> str:
        return self.entry.config

    @property
    def registry_path(self) -> Path:
        return registry_path(self.config)

    @property
    def nodes_dir(self) -> Path:
        return configured_path(self.config, "nodes_dir")

    @property
    def plans_dir(self) -> Path:
        return configured_path(self.config, "plans_dir")

    @property
    def logs_dir(self) -> Path:
        return configured_path(self.config, "logs_dir")

    def connect(self):
        """A short read-only connection (raises :class:`ProjectUnreadable`)."""
        from ..migrations import RegistryVersionError

        try:
            conn = connect_readonly(self.registry_path)
        except FileNotFoundError as exc:
            raise ProjectUnreadable(f"no registry: {exc}") from exc
        except RegistryVersionError as exc:
            raise ProjectUnreadable(f"old format, not readable ({exc})") from exc
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def readable(self) -> tuple[bool, str | None]:
        try:
            with contextlib.closing(self.connect()):
                pass
        except ProjectUnreadable as exc:
            return False, str(exc)
        return True, None

    def sidecars(self) -> sc.Sidecars:
        files = [self.entry.card, *self.entry.labels, *self.entry.panels]
        key = tuple((f, _stat_key(f)) for f in files)
        with self._lock:
            if self._sidecars is None or key != self._sidecars_key:
                self._sidecars = sc.load_sidecars(self.entry)
                self._sidecars_key = key
            return self._sidecars

    def card(self) -> dict[str, Any]:
        found = self.sidecars().card
        return dict(found.data) if found is not None else {}

    # --- fingerprint, facts, view ----------------------------------------------------------------

    def fingerprint(self) -> str:
        reg = registry_key(self.registry_path)
        plan = _newest(self.plans_dir)[0]
        group = _newest(self.logs_dir / "groups", ".jsonl")[1]
        side = self._sidecars_key or ()
        text = f"{reg}|{plan}|{group}|{side}"
        return hashlib.sha1(text.encode()).hexdigest()[:16]

    def registry_as_of(self) -> str | None:
        facts = self._facts
        if facts is not None and facts.metadata.get("updated_at"):
            return facts.metadata["updated_at"]
        return _iso_mtime(self.registry_path)

    def facts(self) -> Facts:
        sidecars = self.sidecars()
        key = (registry_key(self.registry_path), self._sidecars_key)
        with self._lock:
            if self._facts is None or key != self._facts_key:
                with contextlib.closing(self.connect()) as conn:
                    labels = sc.registry_labels(conn, sidecars.labels)
                    facts = Facts.load(conn, self.plans_dir, labels)
                facts.nodes_dir = self.nodes_dir
                self._facts, self._facts_key = facts, key
                self.unit_cache = {}
            return self._facts

    def view(self) -> View:
        facts = self.facts()
        overlay = self.overlay(facts)
        with self._lock:
            key = (id(facts), id(overlay))
            if self._view is None or key != self._view_key:
                self._view = View(facts, overlay)
                self._view_key = key
                self.unit_cache = {}
            return self._view

    def overlay(self, facts: Facts):
        """The overlay for these facts: recomputed when the facts, the newest group log or Slurm's
        answers changed, and not more often than every ``OVERLAY_MIN_SECONDS`` for the same facts."""
        if not self.live_enabled:
            return None
        with self._lock:
            now = time.monotonic()
            same_facts = self._overlay_key is not None and self._overlay_key[0] == id(facts)
            if same_facts and self._overlay_at is not None and now - self._overlay_at < OVERLAY_MIN_SECONDS:
                return self._overlay
            if self.slurm is not None:
                self.slurm.refresh(need=("squeue",))
            group = _newest(self.logs_dir / "groups", ".jsonl")
            key = (id(facts), group, self.slurm.version if self.slurm else 0)
            if key != self._overlay_key:
                self._overlay = compute_overlay(self.config, facts, self.slurm)
                self._overlay_key = (id(facts), group, self.slurm.version if self.slurm else 0)
            self._overlay_at = now
            return self._overlay

    def expire_overlay(self) -> None:
        """Let the next request recompute the overlay (after a forced Slurm refresh)."""
        with self._lock:
            self._overlay_at = None

    def live_as_of(self) -> str | None:
        overlay = self._overlay
        return overlay.as_of if overlay is not None and overlay.available else None

    def freshness(self) -> dict[str, Any]:
        return {"project": self.id, "fingerprint": self.fingerprint(), "registry_as_of": self.registry_as_of(),
                "live_as_of": self.live_as_of()}


def _stat_key(path: str) -> tuple[int, int]:
    try:
        s = os.stat(path)
        return (s.st_size, s.st_mtime_ns)
    except OSError:
        return (-1, -1)


class Projects:
    """The listed projects, by id, sharing one Slurm cache."""

    def __init__(self, entries: Iterable[sc.ProjectEntry], slurm: SlurmWatch | None = None, live: bool = True,
                 problems: Iterable[sc.Problem] = ()):
        self.slurm = slurm
        self.by_id: dict[str, Project] = {}
        for entry in entries:
            self.by_id[entry.id] = Project(entry, slurm, live)
        self.problems = list(problems)

    @classmethod
    def from_file(cls, path: str | Path | None = None, slurm: SlurmWatch | None = None, live: bool = True) -> "Projects":
        found = sc.load_projects_file(path)
        return cls(found.projects, slurm, live, found.problems)

    @classmethod
    def from_roots(cls, roots: Iterable[str | Path], slurm: SlurmWatch | None = None, live: bool = True,
                   projects_file: str | Path | None = None) -> "Projects":
        """Projects named by root (their projects-file entry if they have one, else the defaults)."""
        return cls([sc.find_project_entry(r, projects_file) for r in roots], slurm, live)

    def get(self, pid: str) -> Project:
        if pid not in self.by_id:
            raise KeyError(pid)
        return self.by_id[pid]

    def __iter__(self):
        return iter(self.by_id.values())
