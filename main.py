import ast
import json
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv


def get_template_folders(base_dir: Path) -> list[str]:
    """
    Return sorted names of top-level directories that are real template folders.
    Skip hidden directories, test folders, and Python cache folders.
    """
    excluded_names = {".git", ".venv", "__pycache__", "tests", "test", "venv", "env"}
    return sorted(
        entry.name
        for entry in base_dir.iterdir()
        if entry.is_dir()
        and not entry.name.startswith(".")
        and entry.name not in excluded_names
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
        for sql_file in sorted(schema_dir.glob("*.sql")):
            if not sql_file.is_file():
                continue
            if sql_file.name.endswith("_with_data.sql"):
                template_with_data_sql = str(sql_file.resolve())
            else:
                template_sql = str(sql_file.resolve())

    return template_sql, template_with_data_sql


def get_direct_task_files(folder_path: Path) -> list[str]:
    """
    Return sorted basenames of files sitting directly inside folder_path
    (excludes subdirectories and Python package initializers).
    """
    return sorted(
        entry.name
        for entry in folder_path.iterdir()
        if entry.is_file() and entry.name != "__init__.py"
    )


def extract_cli_params(file_path: Path) -> list[str]:
    """
    Parse argparse ``add_argument`` calls in a Python file and return CLI
    option names without leading dashes (e.g. ``--min-hamming`` -> ``min-hamming``).

    Prefers the first long option (``--...``) among positional string args;
    falls back to the ``dest=`` keyword when no long option is present.
    Non-Python files and parse failures yield an empty list.
    """
    if file_path.suffix != ".py":
        return []

    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []

    params: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "add_argument"):
            continue

        name: str | None = None
        for arg in node.args:
            if (
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and arg.value.startswith("--")
            ):
                name = arg.value.lstrip("-")
                break

        if name is None:
            for kw in node.keywords:
                if (
                    kw.arg == "dest"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ):
                    name = kw.value.value
                    break

        if name and name not in params:
            params.append(name)

    return params


def upsert_model_template(
    conn: sqlite3.Connection,
    template_name: str,
    template_sql: str,
    template_with_data_sql: str | None,
) -> None:
    json_data = '{"db_type": "SQLITE"}'
    conn.execute(
        """
        INSERT INTO S_ModelTemplates
            (TemplateName, TemplateSQL, TemplateWithDataSQL, JsonData, CreatedAt)
        VALUES (?, ?, ?, ?, datetime('now'))
        ON CONFLICT(TemplateName) DO UPDATE SET
            TemplateSQL            = excluded.TemplateSQL,
            TemplateWithDataSQL    = excluded.TemplateWithDataSQL
        """,
        # The backend requires a non-null path and returns 404 for an empty path.
        (template_name, template_sql, template_with_data_sql or "", json_data),
    )


def upsert_task_resolution(
    conn: sqlite3.Connection,
    template_name: str,
    task_name: str,
    working_directory: str,
    execution_file_path: str,
    python_path: str,
    command_line_parameters: str,
) -> None:
    row = conn.execute(
        """
        SELECT 1
        FROM SC_TaskResolution
        WHERE TemplateName = ? AND TaskName = ?
        """,
        (template_name, task_name),
    ).fetchone()

    if row is None:
        # New row: FixedParameters / JSONData stay NULL until set elsewhere.
        conn.execute(
            """
            INSERT INTO SC_TaskResolution
                (TemplateName, TaskName, CeleryTaskName,
                 CommandLineParameters, FixedParameters,
                 WorkingDirectory, ProgramPath, ExecutionFilePath, JSONData)
            VALUES (?, ?, 'celery_app.run_command',
                    ?, NULL,
                    ?, ?, ?, NULL)
            """,
            (
                template_name,
                task_name,
                command_line_parameters,
                working_directory,
                python_path,
                execution_file_path,
            ),
        )
    else:
        conn.execute(
            """
            UPDATE SC_TaskResolution SET
                CeleryTaskName     = 'celery_app.run_command',
                CommandLineParameters = COALESCE(CommandLineParameters, ?),
                WorkingDirectory   = ?,
                ProgramPath        = ?,
                ExecutionFilePath  = ?
            WHERE TemplateName = ? AND TaskName = ?
            """,
            (
                command_line_parameters,
                working_directory,
                python_path,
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

    python_path = sys.executable

    # ── Update the database ───────────────────────────────────────────────────
    conn = sqlite3.connect(db_path)
    try:
        for folder_name in template_folders:
            folder_path = base_dir / folder_name
            print(f"\nProcessing template: '{folder_name}'")

            # S_ModelTemplates
            template_sql, template_with_data_sql = find_schema_sqls(folder_path)
            if template_sql:
                upsert_model_template(
                    conn, folder_name, template_sql, template_with_data_sql
                )
                if template_with_data_sql:
                    print("  S_ModelTemplates  : upserted")
                else:
                    print("  S_ModelTemplates  : upserted (no sample data SQL)")
            else:
                print("  S_ModelTemplates  : skipped (schema-only SQL not found)")

            # SC_TaskResolution
            task_files = get_direct_task_files(folder_path)
            working_dir = str(folder_path)
            for file_name in task_files:
                task_path = folder_path / file_name
                execution_file_path = str(task_path.resolve())
                cli_params = extract_cli_params(task_path)
                # Fall back to ["db"] when a task has no discoverable argparse options.
                cmd_json = json.dumps(cli_params if cli_params else ["db"])
                upsert_task_resolution(
                    conn,
                    template_name=folder_name,
                    task_name=file_name,
                    working_directory=working_dir,
                    execution_file_path=execution_file_path,
                    python_path=python_path,
                    command_line_parameters=cmd_json,
                )
                print(
                    f"  SC_TaskResolution : upserted task '{file_name}' "
                    f"discovered defaults={cmd_json}"
                )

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
