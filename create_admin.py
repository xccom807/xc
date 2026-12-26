"""Create an administrator in an already initialized database in this copy.

The password is prompted interactively and is never stored in this script or
printed. This utility refuses databases outside this isolated project copy.
"""
import argparse
from getpass import getpass
from pathlib import Path

from app import create_app
from extensions import db
from models import User


ROOT = Path(__file__).resolve().parent
ALLOWED_DATABASE_DIRS = (ROOT / "instance", ROOT / ".test-output")


def _approved_database(raw_path):
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file() or not any(path.is_relative_to(root.resolve()) for root in ALLOWED_DATABASE_DIRS):
        raise ValueError("Select an existing database inside this copy's instance or .test-output directory")
    return path


def create_admin_user(*, database_path, username, email, password, password_confirmation):
    path = _approved_database(database_path)
    if not username.strip() or not email.strip():
        raise ValueError("Username and email are required")
    if len(password) < 12:
        raise ValueError("Choose a password with at least 12 characters")
    if password != password_confirmation:
        raise ValueError("The entered passwords do not match")

    app = create_app({
        "SQLALCHEMY_DATABASE_URI": "sqlite:///" + path.as_posix(),
        "AUTO_CREATE_SCHEMA": False,
        "ETH_RPC_URL": "",
        "ETH_SIGNER_PRIVATE_KEY": "",
        "KIMI_API_KEY": "",
        "BLOCKCHAIN_ANCHOR_AUTO": False,
    }, load_env=False)

    with app.app_context():
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        if not inspector.has_table("users"):
            raise ValueError("Initialize the selected database with schema_manager.py first")
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        if not {"auth_version", "disabled_at"} <= user_columns:
            raise ValueError("The selected database does not have the accepted current users schema")
        if User.query.filter_by(user_type="admin").first():
            return False

        admin = User(
            username=username.strip(),
            email=email.strip(),
            full_name="System Administrator",
            user_type="admin",
            reputation_score=100.0,
        )
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Existing initialized SQLite database inside this copy")
    parser.add_argument("--username", required=True)
    parser.add_argument("--email", required=True)
    args = parser.parse_args(argv)
    try:
        password = getpass("Administrator password (12+ characters): ")
        confirmation = getpass("Confirm password: ")
        created = create_admin_user(
            database_path=args.database,
            username=args.username,
            email=args.email,
            password=password,
            password_confirmation=confirmation,
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if created:
        print("Administrator created in the selected local database.")
        return 0
    print("An administrator already exists in the selected database; no account was changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
