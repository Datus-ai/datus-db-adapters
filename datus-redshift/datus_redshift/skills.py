# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.

"""Packaged Amazon Redshift SQL generation guidance."""

from pathlib import Path

_SKILLS_DIR = Path(__file__).resolve().parent / "skills"
_SKILL_FILE = _SKILLS_DIR / "db-redshift-sql" / "SKILL.md"


def get_skills_dir() -> str:
    """Return the skill discovery directory."""
    return str(_SKILLS_DIR)


def get_redshift_sql_generation_notes() -> str:
    """Return the skill body without its YAML frontmatter."""
    lines = _SKILL_FILE.read_text(encoding="utf-8").splitlines(keepends=True)
    if lines and lines[0].rstrip("\r\n") == "---":
        for index, line in enumerate(lines[1:], start=1):
            if line.rstrip("\r\n") == "---":
                return "".join(lines[index + 1 :]).strip()
        raise ValueError(f"Invalid skill frontmatter: {_SKILL_FILE}")
    return "".join(lines).strip()
