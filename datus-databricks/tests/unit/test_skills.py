from importlib.metadata import entry_points
from importlib.resources import files
from pathlib import Path

from datus_databricks.skills import get_databricks_sql_generation_notes


def test_discovered_skill_and_sql_generation_notes_share_packaged_guidance():
    (entry,) = entry_points(group="datus.skills", name="databricks")
    skill = Path(entry.load()()) / "db-databricks-sql" / "SKILL.md"
    packaged = files("datus_databricks").joinpath("skills", "db-databricks-sql", "SKILL.md")
    assert skill.samefile(packaged)
    frontmatter, body = skill.read_text(encoding="utf-8").split("\n---\n", maxsplit=1)
    assert "name: db-databricks-sql" in frontmatter.splitlines()
    assert body.lstrip().startswith("# Databricks SQL Warehouse\n")
    assert get_databricks_sql_generation_notes() == body.strip()
