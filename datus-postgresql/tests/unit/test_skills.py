# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.

import re
from importlib.metadata import entry_points
from importlib.resources import files
from pathlib import Path

import pytest

from datus_db_core import connector_registry
from datus_postgresql import register, skills


def test_packaged_skill_notes_and_references():
    skill = files("datus_postgresql").joinpath("skills", "db-postgresql-sql")
    content = skill.joinpath("SKILL.md").read_text(encoding="utf-8")
    frontmatter, delimiter, body = content.partition("\n---\n")
    assert frontmatter.startswith("---\nname: db-postgresql-sql\n")
    assert delimiter
    notes = skills.get_postgresql_sql_generation_notes()
    assert notes == body.strip()
    assert '"OrderID"' in notes
    references = re.findall(r"\]\((references/[^)]+)\)", notes)
    assert "references/table-design-and-writes.md" in references
    for reference in references:
        assert skill.joinpath(reference).read_text(encoding="utf-8").strip()


def test_notes_without_frontmatter(tmp_path, monkeypatch):
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text("# PostgreSQL SQL\n\nQuery notes.\n", encoding="utf-8")
    monkeypatch.setattr(skills, "_POSTGRESQL_SQL_SKILL", skill_file)
    assert skills.get_postgresql_sql_generation_notes() == "# PostgreSQL SQL\n\nQuery notes."


def test_notes_reject_unterminated_frontmatter(tmp_path, monkeypatch):
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text("---\nname: db-postgresql-sql\n", encoding="utf-8")
    monkeypatch.setattr(skills, "_POSTGRESQL_SQL_SKILL", skill_file)
    with pytest.raises(ValueError, match="Invalid skill frontmatter"):
        skills.get_postgresql_sql_generation_notes()


def test_postgresql_skill_entry_point():
    (entry_point,) = entry_points(group="datus.skills", name="postgresql")
    provider = entry_point.load()
    assert provider is skills.get_skills_dir
    assert Path(provider()).resolve() == files("datus_postgresql").joinpath("skills")


def test_registration_exposes_sql_generation_notes(monkeypatch):
    for name in ("_connectors", "_factories", "_metadata", "_capabilities", "_uri_builders", "_context_resolvers"):
        monkeypatch.setattr(type(connector_registry), name, {})
    register()
    assert connector_registry.get_sql_generation_notes("postgresql") is skills.get_postgresql_sql_generation_notes
