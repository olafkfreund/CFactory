---
status: approved
issue: olafkfreund/Factory#4091
tiers:
  1: "light, one shell function, with a check by hand in the real shell"
files:
  - flake.nix
  - plan/2027-01-02-4091-bootstrap-lock.md
dependencies: []
---

# `bootstrap-venv` brings an existing environment to the lock

## Why
Found in the review of PFactory's same change: `bootstrap-venv` stops when `apps/backend/.venv` exists. After a new
`requirements.lock` the old packages stay, and the shell says that everything is fine.

## Proposed outcome
- **O1.** `bootstrap-venv` always installs the lock; only an environment of another Python version is refused.

## Design
Create the environment when it is missing, then install in both cases. uv needs milliseconds when nothing changed.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 existing environment gets the lock | remove a package in the real shell, run `bootstrap-venv`, it is back | pre-merge |

## Steps
1. `flake.nix`: the function. Check: by hand as above, and with a 3.13 environment.
   Deps: none

## Tests
`nix develop` in a copy.

## Rollback
Revert the commit.

## Deviations

## Evidence

- 1: in `nix develop`, removed `alembic`, ran `just bootstrap` → it is back; with a 3.13 environment → refused, exit 1
- O1: the same check → passed
