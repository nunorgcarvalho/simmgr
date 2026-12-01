"""The simmgr dashboard (docs/dashboard_design.md): a read-only data layer, an API and a web interface.

The data layer (``projects`` to ``snapshot``) has no dependency on FastAPI; ``server`` is a thin
layer over it. Every response has a JSON Schema in ``schemas/``.
"""
