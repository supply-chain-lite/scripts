import argparse
import json
import os
import sys

from compute.optimization.main import main as optimize
from compute.sql_connector import output_data, sql_connect


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--db",
        dest="db_path",
        default=None,
        help="Path to the SQLite database to validate",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    thisDB = args.db_path

    if thisDB is None:
        print(
            "No database path provided. Please use the --db argument to "
            "specify the path to the SQLite database."
        )
        sys.exit(1)

    if not os.path.isfile(thisDB):
        print(f"The specified database path does not exist: {thisDB}")
        sys.exit(1)

    with sql_connect(thisDB) as conn:
        conn.execute("DELETE FROM T_SolverLog")
        optimize(conn)
    json_file = f"{thisDB}_output_data.json"
    with open(json_file, "w") as f:
        json.dump(output_data, f, indent=4)


if __name__ == "__main__":
    main()
