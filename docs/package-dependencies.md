# Package dependencies

The dependency tools report what a Gentoo package **declares it needs**,
one tool per dependency variable. They are **read only** — they never
install, remove, merge, unmerge, or sync, and no package database lock is
held after a call returns. The formal requirements live in the
`package-dependencies` capability spec; the read boundary is
[ADR 0003](adr/0003-typed-portage-facade.md) and
[ADR 0007](adr/0007-read-write-split-applied.md).

## The five tools

| Tool | Variable | What it covers |
|---|---|---|
| `get_build_dependencies` | `BDEPEND` | Tools needed on the **build host** (CBUILD) — cross-compilers, code generators, anything that runs while building but not on the target. |
| `get_target_build_dependencies` | `DEPEND` | What is needed to **build for the target** (CHOST) — headers and libraries the package compiles and links against. |
| `get_runtime_dependencies` | `RDEPEND` | What is needed **at runtime** — the installed package's own requirements. |
| `get_post_dependencies` | `PDEPEND` | Runtime deps **not required immediately** at install time — the mechanism Gentoo uses to break dependency cycles. |
| `get_install_phase_dependencies` | `IDEPEND` | What the `pkg_*` **phase functions** need (e.g. `pkg_postinst`). |

Each tool reports only its own variable and never mixes in another.

## Calling them

All five take the same arguments:

| Argument | Required | Meaning |
|---|---|---|
| `package` | yes | A package atom, `category/package` (no version). |
| `version` | no | A version. When named, that version is reported even when masked; a version the tree does not carry is reported as not found, never substituted. When omitted, the **current unmasked version** is resolved (below). |

## Version resolution

When `version` is omitted, the tool resolves the version a caller would
mean by "the package": it descends the tree's versions from the highest
toward stable and reports the **newest version unmasked for the host
architecture** — a masked live `9999` ebuild is skipped, and a live
ebuild is selected only when it is genuinely unmasked. A named version
bypasses the masking check: if you name it, you get it.

## Response shape

Every tool answers with the same JSON object:

```json
{
  "status": "found | package_not_found | version_not_found | no_version_for_architecture | all_versions_masked | invalid_atom",
  "package": "dev-build/cmake",
  "version": "dev-build/cmake-4.3.5",
  "dep_type": "RDEPEND",
  "dependencies": [ ... ],
  "reason": null
}
```

- `version` is the **resolved** version — the named one, or the newest
  unmasked one — not an echo of the request; it is `null` unless `status`
  is `found`.
- `dep_type` echoes the variable the tool reports.
- `dependencies` is empty exactly when the status reports a non-found
  outcome.
- `reason` explains every failure and is `null` when `found`.

## Dependency entries

The tool returns the **declared** atoms — not resolved to concrete
versions. Each entry of `dependencies` is one of three structured forms:

| Form | Meaning |
|---|---|
| `{"atom": ">=dev-libs/expat-2.0.1"}` | A single declared atom, kept exactly as written — operators (`>=`), slots (`:0=`, `:=`), and package-side USE deps (`[ssl]`) included. |
| `{"or": [ {"atom": "a/b"}, {"atom": "c/d"} ]}` | An OR group: **any one** of the alternatives satisfies the dependency. The group is never flattened into a plain list that could be read as "all alternatives are required". |
| `{"blocker": "!net-misc/ipcalc"}` | A blocker: the package must **not** be installed alongside this one. The `!`/`!!` markers are kept as declared. |

USE conditionals in a dependency string are evaluated against **the
server host's effective USE** — the same `make.conf` the server process
reads. A dependency gated by a flag the host does not carry is excluded;
the result is "what this package declares it needs *on this host*". The
same package can therefore report differently on two hosts, and that is
accepted: it reflects the machine the server runs on, which is what a
caller of this API wants.

Resolving an atom to the concrete version that would be installed is
out of scope — that would be running a resolver, not reporting what the
ebuild declares.

## Failure behaviour

| `status` | When |
|---|---|
| `package_not_found` | The atom is not in the tree. |
| `version_not_found` | The named version is not in the tree. No other version is substituted. |
| `no_version_for_architecture` | The package is in the tree, but none of its versions carries a keyword for the host architecture. |
| `all_versions_masked` | Versions exist for the host architecture but every one is masked — the `reason` says why (unaccepted testing keyword, `package.mask`, …). |
| `invalid_atom` | The atom is a form Portage rejects — a name glob (`category/*`) or a bare category name; the `reason` names the accepted forms (query-conventions). |

Every failure carries a `reason` phrased to be understood and relayed by
an LLM client; the `status` is the stable machine contract. A failure
inside Portage itself propagates and fails the call rather than guessing.
The Portage API traps behind these entry points are documented in
[Portage API traps](portage-api-traps.md).