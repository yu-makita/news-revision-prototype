"""Install the additive speech settings table using existing protected DB settings.

Usage: python -m migration_tools.speech_style_setup --apply
Without --apply, only schema existence is checked. Never logs connection secrets.
"""
import argparse
import json
from pathlib import Path
from .postgres import connection_settings, connect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        settings = connection_settings()
        settings["connect_timeout"] = "5"
        with connect(settings) as conn:
            exists = conn.execute("SELECT to_regclass('app.speech_style_profiles') IS NOT NULL").fetchone()[0]
            if exists or not args.apply:
                print(json.dumps({"speech_style_table_exists": exists, "applied": False}))
                return 0
            sql = Path(__file__).with_name("004_speech_style_profiles.sql").read_text(encoding="utf-8")
            conn.execute(sql)
            print(json.dumps({"speech_style_table_exists": True, "applied": True}))
            return 0
    except Exception as exc:
        print(json.dumps({"applied": False, "error_type": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
