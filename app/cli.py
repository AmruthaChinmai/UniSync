import click
from flask.cli import with_appcontext
from sqlalchemy import inspect, text
from .extensions import db
from .models import Admin

@click.command("init-db")
@with_appcontext
def init_db():
    """Create tables in the configured MySQL database (empty data store)."""
    if not db.engine.url.drivername.startswith("mysql"): raise click.ClickException("DATABASE_URL must use a MySQL driver, for example mysql+pymysql://...")
    db.engine.connect().close(); upgrade_schema(); click.echo("MySQL tables created/upgraded; no records were seeded.")

def upgrade_schema():
    """Small additive migration for installations created before Phase 1."""
    db.create_all()
    required={
        "records": {"stipend_or_reward": "TEXT NULL"},
        "proposals": {"eligibility": "TEXT NULL", "stipend_or_reward": "TEXT NULL", "deadline": "DATE NULL", "apply_url": "VARCHAR(500) NULL"},
        "scan_runs": {"content_hash": "VARCHAR(64) NULL"},
    }
    inspector=inspect(db.engine)
    for table, columns in required.items():
        present={column["name"] for column in inspector.get_columns(table)}
        for name, definition in columns.items():
            if name not in present:
                db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
    db.session.commit()

@click.command("upgrade-db")
@with_appcontext
def upgrade_db():
    """Additive upgrade for Phase 1 fields; preserves all existing data."""
    upgrade_schema(); click.echo("Database schema upgraded.")

@click.command("create-admin")
@click.option("--username", prompt=True)
@click.password_option()
@with_appcontext
def create_admin(username, password):
    if len(password)<12: raise click.ClickException("Use an administrator password of at least 12 characters.")
    if Admin.query.filter_by(username=username).first(): raise click.ClickException("That username already exists.")
    user=Admin(username=username); user.set_password(password); db.session.add(user); db.session.commit(); click.echo("Administrator created.")

def register(app):
    app.cli.add_command(init_db); app.cli.add_command(upgrade_db); app.cli.add_command(create_admin)
