"""QUANTARA v0.2 — AI-native quantitative trading intelligence system."""

import argparse
from collections.abc import Sequence

from quantara.database import check_database, create_database_engine


def main(argv: Sequence[str] | None = None) -> None:
    """Run the QUANTARA command-line entry point."""
    parser = argparse.ArgumentParser(prog="quantara")
    commands = parser.add_subparsers(dest="command")
    database_parser = commands.add_parser("db", help="Database operations")
    database_commands = database_parser.add_subparsers(dest="database_command", required=True)
    database_commands.add_parser("check", help="Check the configured local PostgreSQL database")
    database_commands.add_parser("migrate", help="Apply reviewed database migrations")
    arguments = parser.parse_args(argv)

    if arguments.command == "db" and arguments.database_command == "migrate":
        from alembic import command
        from alembic.config import Config

        config = Config()
        config.set_main_option("script_location", "quantara:migrations")
        command.upgrade(config, "head")
        print("Database schema upgraded to head.")
        return

    if arguments.command == "db" and arguments.database_command == "check":
        engine = create_database_engine()
        try:
            health = check_database(engine)
        finally:
            engine.dispose()
        print(f"PostgreSQL {health.server_version} ready ({health.database})")
        return

    print("QUANTARA v0.2 — foundation online.")
