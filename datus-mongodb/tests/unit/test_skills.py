# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.

import re
from importlib.metadata import entry_points
from importlib.resources import files
from pathlib import Path

import pytest

from datus_db_core import connector_registry
from datus_mongodb import register, skills


def test_packaged_skill_and_references():
    directory = files("datus_mongodb").joinpath("skills", "db-mongodb-sql")
    text = directory.joinpath("SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: db-mongodb-sql\n")
    body = text.split("\n---\n", 1)[1].strip()
    assert skills.get_mongodb_sql_generation_notes() == body
    references = re.findall(r"\]\((references/[^)]+)\)", body)
    assert "references/query-limits-and-documents.md" in references
    for reference in references:
        assert directory.joinpath(*reference.split("/")).read_text(encoding="utf-8").strip()


def test_skill_discovery():
    candidates = entry_points(group="datus.skills", name="mongodb")
    assert len(candidates) == 1
    provider = next(iter(candidates)).load()
    assert provider is skills.get_skills_dir
    assert Path(provider()) == Path(str(files("datus_mongodb"))) / "skills"


def test_registered_notes(monkeypatch):
    for attribute in ("_connectors", "_factories", "_metadata", "_capabilities", "_uri_builders", "_context_resolvers"):
        monkeypatch.setattr(connector_registry, attribute, {})
    register()
    assert connector_registry.get_sql_generation_notes("mongodb") is skills.get_mongodb_sql_generation_notes


def test_notes_without_frontmatter(tmp_path, monkeypatch):
    file = tmp_path / "SKILL.md"
    file.write_text("# SQL\n", encoding="utf-8")
    monkeypatch.setattr(skills, "_SKILL_FILE", file)
    assert skills.get_mongodb_sql_generation_notes() == "# SQL"


def test_unterminated_frontmatter(tmp_path, monkeypatch):
    file = tmp_path / "SKILL.md"
    file.write_text("---\nname: db-mongodb-sql\n", encoding="utf-8")
    monkeypatch.setattr(skills, "_SKILL_FILE", file)
    with pytest.raises(ValueError, match="Invalid skill frontmatter"):
        skills.get_mongodb_sql_generation_notes()
