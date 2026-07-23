import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv


def get_template_folders(base_dir: Path) -> list[str]:
    """
    Return sorted names of top-level directories that do not start with '.'.
    """
    return sorted(
        entry.name
        for entry in base_dir.iterdir()
        if entry.is_dir() and not entry.name.startswith(".")
    )


def find_schema_sqls(folder_path: Path) -> tuple[str | None, str | None]:
    """
    Scan <folder>/schema/ for .sql files.
    Files ending with '_with_data.sql' go to TemplateWithDataSQL;
    all others go to TemplateSQL.
    Returns (template_sql, template_with_data_sql).
    """
    schema_dir = folder_path / "schema"
    template_sql: str | None = None
    template_with_data_sql: str | None = None
    if schema_dir.is_dir():
        for sql_file in schema_dir.glob("*.sql"):
            if sql_file.name.endswith("_with_data.sql"):
                template_with_data_sql = str(sql_file.resolve())
            else:
                template_sql = str(sql_file.resolve())
    return template_sql, template_with_data_sql


def get_direct_task_files(folder_path: Path) -> list[str]:
    """
    Return sorted basenames of files sitting directly inside folder_path
    (excludes subdirectories).
    """
    return sorted(entry.name for entry in folder_path.iterdir() if entry.is_file())


def get_venv_python_path(base_dir: Path) -> str | None:
    """
    Return the absolute path to python.exe inside .venv without searching.
    Uses the standard Windows .venv layout: .venv/Scripts/python.exe
    Returns None if the file does not exist.
    """
    python_exe = base_dir / ".venv" / "Scripts" / "python.exe"
    if python_exe.exists():
        return str(python_exe.resolve())
    return None


def upsert_model_template(
    conn: sqlite3.Connection,
    template_name: str,
    template_sql: str,
    template_with_data_sql: str,
) -> None:
    conn.execute(
        """
        INSERT INTO S_ModelTemplates (TemplateName, TemplateSQL, TemplateWithDataSQL, CreatedAt)
        VALUES (?, ?, ?, datetime('now'))
        ON CONFLICT(TemplateName) DO UPDATE SET
            TemplateSQL            = excluded.TemplateSQL,
            TemplateWithDataSQL    = excluded.TemplateWithDataSQL
        """,
        (template_name, template_sql, template_with_data_sql),
    )


def upsert_task_resolution(
    conn: sqlite3.Connection,
    template_name: str,
    task_name: str,
    working_directory: str,
    execution_file_path: str,
    python_path: str | None,
) -> None:
    row = conn.execute(
        """
        SELECT CommandLineParameters, ProgramPath
        FROM SC_TaskResolution
        WHERE TemplateName = ? AND TaskName = ?
        """,
        (template_name, task_name),
    ).fetchone()

    if row is None:
        # New row: insert with defaults for "do not update if exists" fields.
        conn.execute(
            """
            INSERT INTO SC_TaskResolution
                (TemplateName, TaskName, CeleryTaskName,
                 CommandLineParameters, FixedParameters,
                 WorkingDirectory, ProgramPath, ExecutionFilePath, JSONData)
            VALUES (?, ?, 'celery_app.run_command',
                    '["db"]', NULL,
                    ?, ?, ?, NULL)
            """,
            (
                template_name,
                task_name,
                working_directory,
                python_path,
                execution_file_path,
            ),
        )
    else:
        existing_cmd, existing_program = row
        # CommandLineParameters: keep existing value if present, else default to '["db"]'.
        new_cmd = existing_cmd if existing_cmd is not None else '["db"]'
        # ProgramPath: update only when python_path was found; otherwise keep existing.
        new_program = python_path if python_path is not None else existing_program
        conn.execute(
            """
            UPDATE SC_TaskResolution SET
                CeleryTaskName     = 'celery_app.run_command',
                CommandLineParameters = ?,
                WorkingDirectory   = ?,
                ProgramPath        = ?,
                ExecutionFilePath  = ?
            WHERE TemplateName = ? AND TaskName = ?
            """,
            (
                new_cmd,
                working_directory,
                new_program,
                execution_file_path,
                template_name,
                task_name,
            ),
        )


def main() -> None:
    base_dir = Path(__file__).parent.resolve()

    # ── Load configuration ────────────────────────────────────────────────────
    load_dotenv(base_dir / ".env")
    db_path = os.getenv("SQLITE_DB_PATH")
    if not db_path:
        raise ValueError("SQLITE_DB_PATH is not set in .env")
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"Database file not found: {db_path}")

    # ── Discover template folders ─────────────────────────────────────────────
    template_folders = get_template_folders(base_dir)
    if not template_folders:
        print("No template folders found.")
        return

    python_path = get_venv_python_path(base_dir)
    if python_path:
        print(f"Found venv python: {python_path}")
    else:
        print(
            "No .venv/Scripts/python.exe found; ProgramPath will not be updated for existing rows."
        )

    # ── Update the database ───────────────────────────────────────────────────
    conn = sqlite3.connect(db_path)
    try:
        for folder_name in template_folders:
            folder_path = base_dir / folder_name
            print(f"\nProcessing template: '{folder_name}'")

            # S_ModelTemplates
            template_sql, template_with_data_sql = find_schema_sqls(folder_path)
            if template_sql and template_with_data_sql:
                upsert_model_template(
                    conn, folder_name, template_sql, template_with_data_sql
                )
                print("  S_ModelTemplates  : upserted")
            else:
                print("  S_ModelTemplates  : skipped (SQL files not found in schema/)")

            # SC_TaskResolution
            task_files = get_direct_task_files(folder_path)
            working_dir = str(folder_path)
            for file_name in task_files:
                execution_file_path = str((folder_path / file_name).resolve())
                upsert_task_resolution(
                    conn,
                    template_name=folder_name,
                    task_name=file_name,
                    working_directory=working_dir,
                    execution_file_path=execution_file_path,
                    python_path=python_path,
                )
                print(f"  SC_TaskResolution : upserted task '{file_name}'")

        conn.commit()
        print(
            f"\nDone. {len(template_folders)} template(s) processed: {template_folders}"
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
