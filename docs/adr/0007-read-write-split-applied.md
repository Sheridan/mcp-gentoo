# 0007. The read/write split, applied to package inspection

Package inspection reads through the Portage Python API — behind the typed
adapter in `src/mcp_gentoo/portage_read.py` — and no `emerge` subprocess is
involved, because inspection never writes. This is the preference recorded
in [ADR 0003](0003-typed-portage-facade.md) and design decision 13 of the
`add-project-foundation` change, applied to the first functional capability:
the read side of the typed facade is now real code over the verified entry
points (`cp_list`, `aux_get`, `vardb.cpv_exists`, `getmaskingstatus`), and
the write side stays out of scope until a change that needs it lands.

The split remains a **preference, not a hard rule**: the merge orchestration
lives in a private module with no stability guarantee, which is why writes go
through the `emerge` subprocess — but a future operation may justify a
different boundary, and that decision gets its own ADR.

What this record adds beyond ADR 0003 is the concrete shape of the applied
split: reads cross exactly one boundary (the adapter, audited by
`tests/unit/test_portage_boundary.py`), and the four Portage API traps the
entry points carry are recorded in `docs/portage-api-traps.md` so the next
reader diagnoses a break against Portage 3.x instead of rediscovering it.