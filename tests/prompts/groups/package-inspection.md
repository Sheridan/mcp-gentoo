# Package inspection

The `inspect_package` tool in depth: what the tree and the installed
database know about one atom, and how every refusal reads. Read-only module —
safe on any server.

## Target

Any running server.

## Prerequisites

A reachable server and a client chat connected to it.

## Scenarios

### 1. The full picture

```text
Tell me everything you know about dev-libs/libev: which versions the tree
carries, which are installed here, the slot, the license, the description,
and which package sets it belongs to. For each version, also report what
the host's keyword configuration grants it, which keyword it is accepted
with here, which per-package env files the host's configuration applies to
it, and whether the version is masked on this host — with the reasons.
Separate what the tree knows from what this host actually has installed.
```

Observe:

1. Tree facts and installed facts arrive distinguished, per version — not
   merged into one blob.
2. Set membership resolves (the whitelisted, Portage-implemented sets), and
   the answer says which sets those are rather than enumerating everything.
3. The keyword fields stay distinguished: `architectures` (the tree's own
   declaration), `configured_keywords` (what the host's configuration
   records for the version), `effective_keywords` (what the version is
   accepted with here) — and an empty effective list is reported as a fact,
   never as a masking verdict.
4. The `envs` field lists the env files that apply to the version — the
   `package.env` records matching it, in application order — and the answer
   does not claim an env's `USE` is folded into the USE flags: those stay the
   host baseline, and an empty `envs` is reported as "no env applies", not an
   error.
5. The masking fields agree: `masked` is true exactly when
   `masking_reasons` is non-empty, and the reasons name the mechanism —
   `package.mask` for a mask-configuration or profile mask, the keyword
   vocabulary for a keyword requirement — so the transcript shows which
   family of tools would act, not just that something blocks the package.

### 2. The three refusals

```text
Now show me how the server refuses, one at a time:
1. a package that does not exist at all — nonexistent-category/nothing-9999;
2. an existing package pinned to a version that surely is not there — pick a
   real package from the tree and append a fake version like 9999.9999;
3. a form Portage rejects outright — a bare category name like dev-libs, or a
   name glob like dev-libs/*.
Report the exact status and reason each time.
```

Observe:

1. Case 1 returns `package_not_found`, case 2 `version_not_found` — the two
   are distinct statuses, not one generic error.
2. Case 3 returns `invalid_atom` with a reason; the refused form is never
   silently widened into a list of matches (query-conventions).
3. Each refusal carries a human- and LLM-readable reason — the transcript
   shows the reason text, not just the status token.

## Covers

- `inspect_package`
