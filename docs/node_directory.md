# The node directory, claims and run-node

Every node has one directory, `nodes/<id>/`, whatever its kind:

```
nodes/<id>/
    spec.json         identity and complete spec (simmgr/nodestore.py)
    artifact/         the tool's output; exists only when complete
        artifact.json   the completion marker, always inside the finished directory
        ...             the tool's files (summary.json is conventional, see below)
    events.jsonl      append-only events of every attempt on the node
    claim/            exists only while one process builds the node
        owner.json      token, host, pid, slurm_job_id, slurm_array_task_id, started
        heartbeat       touched every 30 s by the owner
    work-<token>/     a build in progress (renamed to artifact/ on success)
```

## Completion
The marker is the only definition of "complete". `artifact.json` holds the node id, identity
digest, spec digest, kind, tool, tool version, simmgr version, every file with size and sha256,
the tool's `summary`, creation time, elapsed seconds and the owner. A tool builds in
`work-<token>/`; simmgr writes the marker there last and renames the directory to `artifact/`, so
`artifact/` is either absent or complete. A tool supplies its summary by returning a mapping
from `run` or by writing `summary.json`; `artifact.json` is reserved. An artifact must not store
absolute paths to its own files (it is built in a different directory from where it ends).
`check_artifact(verify=)` is `marker`, `size` (default: files exist with the recorded size) or
`full` (re-hash).

The marker also records `inputs`: for each parent, the digest of the parent's artifact content
(`artifact_digest`: file names, sizes and sha256 sums) at build time. `stale_inputs(nodes_dir,
node_id)` lists the parents whose current artifact differs, which is how a child built before a
`--force` rebuild that changed content is detected (`--force` itself keeps descendants; see
`docs/scheduling.md`). Markers written before this field report nothing.

## Claims
A claim is made by renaming a fully written `claim.tmp-<token>/` to `claim/`; a rename onto a
non-empty directory fails, so one process wins, atomically, across nodes of a shared file system.
Stale rule: a claim is stale when (1) it was made on this host and its pid is gone, or (2) its
heartbeat is older than `--stale-after` seconds (default 900) on the file system's own clock
(measured by stamping a probe file, so clock skew does not matter), or (3) it has no readable
`owner.json` and the directory itself is that old. Breaking is serialized by `claim.breaking/`;
a leftover breaker lock expires by the same age. An owner re-checks its token before publishing,
and publication fails if an artifact already exists, so a frozen owner that wakes up after being
replaced discards its work instead of overwriting.

## Commands
`simmgr run-node --node ID [--tool module:object] [--force] [--stale-after S]` prints one JSON
line. Exit codes: 0 built or skipped, 1 failed, 3 blocked (a parent has no complete artifact),
75 claimed by another process. `simmgr run-node-group --node ID ... | --nodes-file F
[--cache-size N] [--group-log F]` runs a list in one process: parents before children, nodes of
one main parent adjacent, parents loaded once through `ctx.load` (an LRU of `--cache-size`).
Without `--tool` the tool is read from the registry's `nodes.tool`.
