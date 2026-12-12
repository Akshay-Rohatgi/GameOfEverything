"""planner._context.atom_list tolerates malformed atom frontmatter."""

from __future__ import annotations

import goe.planner._context as context


def test_atom_list_skips_empty_frontmatter_without_crashing(tmp_path, monkeypatch):
    (tmp_path / "empty.md").write_text("---\n---\n# Atom with an empty frontmatter block\n")
    (tmp_path / "good.md").write_text("---\nid: good\ndescription: A good atom. More text.\n---\n")
    monkeypatch.setattr(context, "_WEB_ATOMS_DIR", tmp_path)
    context.atom_list.cache_clear()
    try:
        listing = context.atom_list()
    finally:
        context.atom_list.cache_clear()
    assert "- `empty` — " in listing  # falls back to the file name
    assert "- `good` — A good atom" in listing
