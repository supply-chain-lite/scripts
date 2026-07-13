import argparse
import os
import sys

from compute.sql_connector import sql_connect
from compute.utilityMethods.propogate_demand import main as propogate_demand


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
        propogate_demand(conn)


if __name__ == "__main__":
    main()
