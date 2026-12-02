# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.

import re
from importlib.metadata import entry_points
from importlib.resources import files
from pathlib import Path

import pytest

from datus_clickhouse import register, skills
from datus_db_core import connector_registry


def test_packaged_skill_and_references():
    directory = files("datus_clickhouse").joinpath("skills", "db-clickhouse-sql")
    text = directory.joinpath("SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: db-clickhouse-sql\n")
    body = text.split("\n---\n", 1)[1].strip()
    assert skills.get_clickhouse_sql_generation_notes() == body
    references = re.findall(r"\]\((references/[^)]+)\)", body)
    assert "references/table-design-and-writes.md" in references
    for reference in references:
        assert directory.joinpath(*reference.split("/")).read_text(encoding="utf-8").strip()


def test_skill_discovery():
    candidates = entry_points(group="datus.skills", name="clickhouse")
    assert len(candidates) == 1
    provider = next(iter(candidates)).load()
    assert provider is skills.get_skills_dir
    assert Path(provider()) == Path(str(files("datus_clickhouse"))) / "skills"


def test_registered_notes(monkeypatch):
    for attribute in ("_connectors", "_factories", "_metadata", "_capabilities", "_uri_builders", "_context_resolvers"):
        monkeypatch.setattr(connector_registry, attribute, {})
    register()
    assert connector_registry.get_sql_generation_notes("clickhouse") is skills.get_clickhouse_sql_generation_notes


def test_notes_without_frontmatter(tmp_path, monkeypatch):
    file = tmp_path / "SKILL.md"
    file.write_text("# SQL\n", encoding="utf-8")
    monkeypatch.setattr(skills, "_SKILL_FILE", file)
    assert skills.get_clickhouse_sql_generation_notes() == "# SQL"


def test_unterminated_frontmatter(tmp_path, monkeypatch):
    file = tmp_path / "SKILL.md"
    file.write_text("---\nname: db-clickhouse-sql\n", encoding="utf-8")
    monkeypatch.setattr(skills, "_SKILL_FILE", file)
    with pytest.raises(ValueError, match="Invalid skill frontmatter"):
        skills.get_clickhouse_sql_generation_notes()
