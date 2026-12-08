# 0003. A typed facade isolates Portage

All Portage access goes through a thin, fully type-annotated adapter layer
under `src/`. The untyped `portage` package is imported only inside that
layer, and mypy's `ignore_missing_imports` override is scoped to `portage`
and nothing else.

This is what makes mypy strict survivable: without the boundary, every call
site would need `# type: ignore`, or strict mode would have to be weakened
globally. Writing stubs for `portage` was rejected as disproportionate
maintenance against an internal, moving API.

Reads go through the Portage Python API; writes (install, remove, sync) go
through the `emerge` subprocess, because the merge orchestration lives in a
private module (`_emerge.main`) with no stability guarantee. This read/write
split is a recorded preference, not a rule: a future operation may justify a
different boundary, and that decision gets its own ADR.