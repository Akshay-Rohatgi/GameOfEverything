"""Shared atom content utilities for the construction crew.

Provides section-level extraction from atom markdown files to inject guidance
at different stages of the build pipeline, plus the atom->service bridge that
lets an atom declare which service recipe must install its dependencies.
"""

from pathlib import Path

_ATOMS_DIR = Path(__file__).resolve().parent.parent.parent / "atoms"


def _frontmatter(atom_id: str) -> dict:
    """Parse the YAML frontmatter block of an atom, or {} if absent/not found."""
    import yaml

    text = load_atom(atom_id)
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        return yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return {}


def supported_families(atom_id: str) -> list[str]:
    """Distro families this atom supports, from the frontmatter ``families`` field.

    Returns ``[]`` when the atom declares none, which means *universal* — the atom
    works on every distro family. A non-empty list (e.g. ``["debian"]``) restricts the
    atom to those families: the planner must not place it on a host whose
    ``DistroProfile.family`` is not listed, and the build fails fast if it would.

    Used for atoms whose technique is inherently tied to one family and cannot be made
    portable (e.g. ``motd_command_injection`` relies on Debian/Ubuntu's
    ``/etc/update-motd.d`` dynamic MOTD, which does not exist on the Red Hat family).
    """
    value = _frontmatter(atom_id).get("families")
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def required_services(atom_id: str) -> list[str]:
    """Static service recipe IDs this atom always needs pre-installed.

    Declared in the atom's frontmatter as ``requires_service`` (a single id or a
    list of ids) for atoms welded to one service (e.g. ``postgres_rce``). Returns
    ``[]`` when the atom declares none.

    This is the atom->service bridge: the planner unions these into
    ``System.services`` so the deterministic, distro-aware service layer installs
    the package (apt on Debian, dnf on a future Red Hat profile), instead of the
    atom hardcoding a package-manager command in its prose.

    Generic, parameterized atoms (whose service depends on a plan-time choice)
    declare ``requires_service_by`` instead — see ``resolve_required_services``.
    """
    value = _frontmatter(atom_id).get("requires_service")
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def resolve_required_services(atom_id: str, config: dict | None = None) -> list[str]:
    """All service recipes this atom needs, given the entity's pinned ``config``.

    Combines two sources, in order, de-duplicated:

    * static ``requires_service`` — atoms welded to a single service; and
    * dynamic ``requires_service_by`` — parameterized atoms whose service depends
      on a plan-time choice. Shape::

          requires_service_by:
            var: db_type            # which entity.config key selects the service
            map: {mysql: mysql, postgres: postgres, redis: redis}

      The chosen value (``config[var]``) is looked up in ``map`` to get the recipe
      id. A value with no mapping (e.g. a service we have no recipe for yet, or one
      that needs no recipe) contributes nothing — the bridge degrades gracefully
      rather than erroring.

    ``config`` is ``entity.config``; an empty/absent config yields only the static
    services, so fixed-service atoms behave exactly as before.
    """
    services = list(required_services(atom_id))

    spec = _frontmatter(atom_id).get("requires_service_by")
    if isinstance(spec, dict):
        var = spec.get("var")
        mapping = spec.get("map") or {}
        chosen = (config or {}).get(var) if var else None
        recipe = mapping.get(chosen) if chosen is not None else None
        if recipe and recipe not in services:
            services.append(str(recipe))

    return services


def load_atom(atom_id: str) -> str:
    """Read full atom markdown content by ID.

    Searches atoms/ directory recursively for {atom_id}.md.
    Returns the full file content, or a fallback string if not found.
    """
    for path in _ATOMS_DIR.rglob(f"{atom_id}.md"):
        return path.read_text()
    return f"(atom {atom_id!r} not found)"


LOOT_METADATA_KEY = "loot"


def strip_loot_metadata(markdown: str) -> str:
    """Remove the top-level ``loot:`` frontmatter block from atom markdown.

    The loot-graph scenario model keeps its contract (owned resources, loot,
    acquisition hints) under a single ``loot:`` key. The entity-graph builders
    don't use it, so it is removed before an atom is placed in their prompts.
    Text without that key is returned unchanged, byte for byte, so existing
    prompts are unaffected.
    """
    if not markdown.startswith("---"):
        return markdown
    parts = markdown.split("---", 2)
    if len(parts) < 3:
        return markdown
    lines = parts[1].split("\n")
    # The final element is the text between the last newline and the closing
    # "---" (normally empty). It is never part of a block, so keep it as-is.
    *body, tail = lines
    kept, skipping = [], False
    for line in body:
        if line.startswith(f"{LOOT_METADATA_KEY}:"):
            skipping = True
            continue
        # A block ends at the next top-level (non-indented, non-blank) line.
        if skipping and line and not line[0].isspace():
            skipping = False
        if not skipping:
            kept.append(line)
    if len(kept) == len(body):
        return markdown
    return "---".join([parts[0], "\n".join([*kept, tail]), parts[2]])


def load_atom_for_prompt(atom_id: str) -> str:
    """Atom markdown for builder prompts, without loot-model metadata."""
    return strip_loot_metadata(load_atom(atom_id))


def extract_section(markdown: str, heading: str) -> str:
    """Extract content between a heading and the next heading (or EOF).

    Atom markdown uses ### Heading: or ### Heading format.
    This function is tolerant of trailing colon presence/absence.

    Args:
        markdown: Full atom markdown content
        heading: Section name (e.g., "Logic Requirements", "Synthesis Guidance")

    Returns:
        Section content (stripped), or empty string if not found.
    """
    lines = markdown.split("\n")
    section_lines = []
    in_section = False

    # Normalize heading for comparison (remove trailing colon if present)
    target = heading.rstrip(":")

    for line in lines:
        # Check if this is a section header
        if line.startswith("###"):
            header_text = line[3:].strip().rstrip(":")

            if header_text == target:
                in_section = True
                continue
            elif in_section:
                # Hit the next section, stop collecting
                break

        if in_section:
            section_lines.append(line)

    return "\n".join(section_lines).strip()


def load_logic_requirements(atom_id: str) -> str:
    """Load the Logic Requirements section from an atom.

    This section contains numbered constraints that MUST be true for the
    vulnerability to exist (e.g., "query MUST use string concatenation").
    Used as constraints before generation to prevent fundamental mistakes.
    """
    atom_content = load_atom(atom_id)
    if "(atom" in atom_content and "not found)" in atom_content:
        return ""
    return extract_section(atom_content, "Logic Requirements")


def load_synthesis_guidance(atom_id: str) -> str:
    """Load the Synthesis Guidance section from an atom.

    This section contains runtime-specific code patterns for implementing
    the vulnerability. Used during self-review as a verification checklist.
    """
    atom_content = load_atom(atom_id)
    if "(atom" in atom_content and "not found)" in atom_content:
        return ""
    return extract_section(atom_content, "Synthesis Guidance")


def load_testing_guidance(atom_id: str) -> str:
    """Load the Testing Guidance section from an atom.

    This section contains L1/L2 verification steps and example exploitation
    commands. Used during attacker self-review as a verification checklist.
    """
    atom_content = load_atom(atom_id)
    if "(atom" in atom_content and "not found)" in atom_content:
        return ""
    return extract_section(atom_content, "Testing Guidance")
