# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.

"""PostgreSQL SQL skill discovery and notes hook."""

from pathlib import Path

_SKILLS_DIR = Path(__file__).resolve().parent / "skills"
_POSTGRESQL_SQL_SKILL = _SKILLS_DIR / "db-postgresql-sql" / "SKILL.md"


def get_skills_dir() -> str:
    """Return the directory exposed through the ``datus.skills`` entry point."""
    return str(_SKILLS_DIR)


def get_postgresql_sql_generation_notes() -> str:
    """Return the PostgreSQL skill body without its YAML frontmatter."""
    content = _POSTGRESQL_SQL_SKILL.read_text(encoding="utf-8")
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\n") != "---":
        return content.strip()
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip("\n") == "---":
            return "".join(lines[index + 1 :]).strip()
    raise ValueError(f"Invalid skill frontmatter: {_POSTGRESQL_SQL_SKILL}")
