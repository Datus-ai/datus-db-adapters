# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.

"""Discover the bundled Databricks SQL skill and expose its body to SQL prompts."""

from pathlib import Path

_SKILLS_DIR = Path(__file__).resolve().parent / "skills"


def get_skills_dir() -> str:
    return str(_SKILLS_DIR)


def get_databricks_sql_generation_notes() -> str:
    skill = _SKILLS_DIR / "db-databricks-sql" / "SKILL.md"
    content = skill.read_text(encoding="utf-8")
    _, separator, body = content.partition("\n---\n")
    if not content.startswith("---\n") or not separator:
        raise ValueError(f"Invalid skill frontmatter in {skill}")
    return body.strip()
