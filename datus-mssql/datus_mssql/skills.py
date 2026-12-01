from pathlib import Path


def get_skills_dir():
    return str(Path(__file__).parent / "skills")


def sql_generation_notes():
    text = (Path(get_skills_dir()) / "db-mssql-sql" / "SKILL.md").read_text(encoding="utf-8")
    return text.split("\n---\n", 1)[1].strip()
