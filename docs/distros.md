# Distributions and multi-host scenarios

GoE builds scenarios across multiple Linux distributions and can place different
hosts of one scenario on different distributions. This document covers the distro
model, what is supported, how mixed-distro cross-host chains work, and how to add a
new distribution.

See also the [v2 specification](architecture/v2_spec.md) for where distro selection
sits in the pipeline (Step 0, *design systems*, assigns an OS per host).

---

## The distro model

Everything the container and packaging layers need to run and operate one OS lives
in a single `DistroProfile` ([`goe/distros.py`](../goe/distros.py)). A profile carries:

| Field             | Meaning |
|-------------------|---------|
| `name`            | Canonical distro name, e.g. `ubuntu` |
| `family`          | Grouping for recipes and lint rules: `debian` or `rhel` |
| `image`           | Docker base image |
| `package_manager` | `apt` (Debian family) or `dnf` (Red Hat family) |
| `base_packages`   | Packages installed into every fresh container of this OS |
| `package_aliases` | Canonical package name → this distro's real package name |
| `has_systemd`     | `False` in our containers → background processes, not `systemctl` |

Scenarios, recipes, and atoms are written against **canonical** names (packages,
services, tools). The profile resolves those to the real names for its package
manager, so one recipe works on every distro in its family without edits. The
**family** is the unit of portability: a new Debian-family distro inherits every
Debian recipe, template, and lint rule unchanged.

---

## Supported distributions

| Distro   | Family   | Image                              | Pkg mgr | systemd |
|----------|----------|------------------------------------|---------|---------|
| `ubuntu` | `debian` | `ubuntu:22.04`                     | apt     | no      |
| `debian` | `debian` | `debian:12`                        | apt     | no      |
| `mint`   | `debian` | `linuxmintd/mint21.3` (by digest)  | apt     | no      |
| `rocky`  | `rhel`   | `rockylinux:9`                     | dnf     | no      |

`rocky` is our RHEL 9 stand-in: a scenario that asks for "a RHEL box" needs the
Red Hat family, not a specific clone. Common spellings resolve to a canonical
profile via the alias table in `goe/distros.py` — `rhel`, `rhel9`, `redhat`,
`almalinux`, `centos` → `rocky`; `bookworm` → `debian`; `linuxmint`, `mint21.3`
→ `mint`; and so on. `normalize_os()` is the single entry point for resolution and
raises on an unknown OS. `available_distros()` lists the canonical names.

---

## Service recipes

The nine service recipes in [`goe/services/recipes/`](../goe/services/recipes/) are
distro-aware: each resolves package names, service-control commands, and config
paths through the active profile.

```
apache   ftp   mongodb   mysql   nginx   openssh   postgres   redis   samba
```

Because there is no systemd in the containers, nothing auto-starts a service. The
recipe layer owns start-up (via background processes), and
`DistroProfile.sanitize_service_control()` rewrites `systemctl ...` and bare
service-control calls the LLM may still emit (e.g. `apachectl graceful` →
`apachectl start || apachectl graceful`) so a generated script does not fail under
`set -e` against a service the recipe already manages.

### Atom/family guard

Some atoms are distro- or family-specific (e.g. an atom that writes an
`apt`-only config, or a heavyweight CMS atom). A guard checks each atom against the
target host's family during planning so a scenario cannot place an atom on a
distro it does not support; unsupported combinations are rejected before any build
work happens rather than failing mid-build.

---

## Mixed-distro cross-host chains

A single scenario can span hosts on different distributions. Step 0 of the pipeline
assigns an OS per host, and the topology environment builds each host from its own
profile on one bridge network with DNS aliases, so a chain can pivot from a host of
one family to a host of another.

**Live-verified** (2026-11-29): a mixed **Rocky web host + Debian database host**
cross-host chain — PHP command-injection on the Rocky web host → SSH private-key
theft → pivot to the Debian host → PostgreSQL `COPY ... TO PROGRAM` RCE — builds
and runs end to end (4/4 entities across 2 hosts, full chain executed).

Other live-verified Red Hat results: PostgreSQL trust-auth → `COPY TO PROGRAM` RCE
on Rocky, and the WordPress / phpMyAdmin heavyweight atoms building on Rocky.

> A single successful run is not a success *rate* — builds are stochastic. Use
> `--repeats N` to measure a rate.

---

## Smoke harness

[`scripts/distro_smoke.py`](../scripts/distro_smoke.py) exercises only the
deterministic distro + service layers (no LLM, **zero Bedrock credits**), so it is
the cheap way to catch distro-portability breakage before a live build. It exits
non-zero on any failure, so CI and scripts can gate on it.

**Single-host** — one bare container per service for one distro:

```bash
# All recipes on Rocky (default distro):
python scripts/distro_smoke.py rocky

# Restrict to specific services:
python scripts/distro_smoke.py debian nginx postgres
```

Each service runs `bootstrap_command()` → `deploy_all()` (install → configure →
start with gate) → the recipe healthcheck.

**Multi-host** — a fleet of containers on one bridge network (mixed distros allowed),
reproducing the topology environment, then checking cross-host reachability:

```bash
python scripts/distro_smoke.py multi web:rocky:nginx db:debian:postgres
python scripts/distro_smoke.py multi a:rocky:redis b:rocky:mysql c:ubuntu:nginx
```

A host spec is `name:distro:svc1,svc2` (distro defaults to `rocky`; services
optional). The run reports per-host deploy/health and, for every ordered host pair,
whether each host can resolve and reach the other's declared service ports — the
distro-sensitive multi-host surface (DNS alias + per-profile deploy + binding).

---

## Adding a distribution

Everything a new distro needs is a `DistroProfile`. For a distro in an existing
family (`debian` or `rhel`) this is the whole job; recipes, templates, and lint
rules are inherited.

1. **Add the profile** to `_PROFILES` in [`goe/distros.py`](../goe/distros.py):
   set `name`, `family`, `image` (pin by digest if there is no official image, as
   `mint` does), `package_manager`, the family's `base_packages` and
   `package_aliases`, and `has_systemd=False` (our containers have no init).
2. **Add alias spellings** to `_ALIASES` so the common and legacy spellings the LLM
   might emit resolve to the canonical name.
3. **If it is a *new family*** (e.g. an Alpine `apk` target), also add: the
   package-manager branches in `update_cmd()` / `install_cmd()`, a family base-package
   tuple and alias map, any family-specific entries in `sanitize_service_control()`,
   and family handling in each service recipe. This is the larger job — a new family
   is new portability surface, not just a new image.
4. **Smoke-test it** before any live build:

   ```bash
   python scripts/distro_smoke.py <new-distro>
   python scripts/distro_smoke.py multi web:<new-distro>:nginx db:debian:postgres
   ```

5. **Only then** spend credits on a live `goe run`.
