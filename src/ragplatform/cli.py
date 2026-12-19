"""`ragctl`: operator command line (tenants, keys, local ingest, evaluation gate)."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from ragplatform.bootstrap import create_tenant, issue_key
from ragplatform.config import get_settings
from ragplatform.container import build_container
from ragplatform.domain.models import Classification, Role


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ragctl", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("create-tenant", help="create a tenant and print its one-time admin key")
    t.add_argument("name")
    t.add_argument("--region", default="ap-southeast-1")

    k = sub.add_parser("issue-key", help="issue an API key for an existing tenant")
    k.add_argument("tenant_id", type=uuid.UUID)
    k.add_argument("subject")
    k.add_argument("--role", action="append", default=[], choices=[r.value for r in Role])
    k.add_argument("--group", action="append", default=[])
    k.add_argument("--clearance", default="internal")

    m = sub.add_parser("migrate", help="apply SQL migrations with RAG_MIGRATION_DATABASE_URL")
    m.add_argument("--dir", default="migrations", type=Path)
    m.add_argument(
        "--create-login-role",
        metavar="NAME",
        help="also create a LOGIN role in rag_app, password from RAG_RUNTIME_DB_PASSWORD (local stacks)",
    )

    e = sub.add_parser("eval", help="run the offline evaluation suite and enforce its thresholds")
    e.add_argument("--suite", default="eval", type=Path)
    e.add_argument("--report", type=Path)

    d = sub.add_parser("demo", help="run the API in memory with the demo bank corpus and sample keys")
    d.add_argument("--port", type=int, default=8000)
    d.add_argument("--corpus", type=Path, default=Path("eval/corpus"))

    args = parser.parse_args(argv)
    settings = get_settings()

    if args.cmd == "eval":
        from ragplatform.eval.harness import run_suite

        report = run_suite(args.suite)
        text = json.dumps(report.as_dict(), indent=2)
        if args.report:
            args.report.write_text(text + "\n")
        print(text)
        return 0 if report.passed else 1

    if args.cmd == "demo":
        return demo(args.port, args.corpus)

    if args.cmd == "migrate":
        return migrate(args.dir, args.create_login_role)

    container = build_container(settings)
    pepper = settings.api_key_pepper.get_secret_value()
    if args.cmd == "create-tenant":
        tenant, key = create_tenant(container.repo, pepper, args.name, args.region)
        print(
            json.dumps(
                {
                    "tenant_id": str(tenant.id),
                    "admin_api_key": key,
                    "note": "the key is shown once; store it in a secrets manager",
                }
            )
        )
        return 0
    if args.cmd == "issue-key":
        found = container.repo.get_tenant(args.tenant_id)
        if found is None:
            print("tenant not found", file=sys.stderr)
            return 1
        key = issue_key(
            container.repo,
            pepper,
            found,
            args.subject,
            {Role(r) for r in args.role or ["reader"]},
            set(args.group),
            Classification.parse(args.clearance),
        )
        print(json.dumps({"api_key": key}))
        return 0
    return 1


def demo(port: int, corpus: Path) -> int:
    """Seed an in-memory tenant with the demo corpus, print sample keys and serve the API locally."""
    import uvicorn

    from ragplatform.api.app import create_app
    from ragplatform.config import Settings
    from ragplatform.domain.models import Principal
    from ragplatform.eval.harness import parse_front_matter

    settings = Settings(env="development")
    container = build_container(settings)
    pepper = settings.api_key_pepper.get_secret_value()
    tenant, admin_key = create_tenant(container.repo, pepper, "Meridian Straits Bank (demo)", "ap-southeast-1")
    loader = Principal(
        tenant.id, "demo-loader", frozenset({Role.ADMIN}), frozenset(), Classification.RESTRICTED, "demo"
    )
    for path in sorted(corpus.glob("*.md")):
        label, groups, body = parse_front_matter(path.read_text(encoding="utf-8"))
        container.ingestion.submit(loader, path.name, "text/markdown", body.encode(), label, groups)
    keys = {
        "admin": admin_key,
        "teller (internal, retail)": issue_key(
            container.repo, pepper, tenant, "teller", {Role.READER}, {"retail"}, Classification.INTERNAL
        ),
        "compliance analyst (confidential, compliance)": issue_key(
            container.repo, pepper, tenant, "analyst", {Role.READER}, {"compliance"}, Classification.CONFIDENTIAL
        ),
        "executive (restricted, exec-committee)": issue_key(
            container.repo, pepper, tenant, "cfo", {Role.READER}, {"exec-committee"}, Classification.RESTRICTED
        ),
    }
    print("Demo keys (in memory, gone when you stop the server):")
    for who, key in keys.items():
        print(f"  {who}: {key}")
    print(f"Workspace: http://127.0.0.1:{port}/app/  API docs: http://127.0.0.1:{port}/docs")
    uvicorn.run(create_app(container), host="127.0.0.1", port=port, log_level="warning")
    return 0


def migrate(directory: Path, login_role: str | None = None) -> int:
    """Apply each migrations/NNN_*.sql once, in order, as the privileged migration role."""
    import os

    import psycopg

    dsn = os.environ.get("RAG_MIGRATION_DATABASE_URL")
    if not dsn:
        print("RAG_MIGRATION_DATABASE_URL is not set", file=sys.stderr)
        return 2
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        for path in sorted(directory.glob("[0-9][0-9][0-9]_*.sql")):
            if path.stem in applied:
                continue
            with conn.transaction():
                conn.execute(path.read_text())  # trusted repository file, not user input
            print(f"applied {path.stem}")
        if login_role:
            from psycopg import sql

            password = os.environ.get("RAG_RUNTIME_DB_PASSWORD", "")
            if not password:
                print("RAG_RUNTIME_DB_PASSWORD is not set", file=sys.stderr)
                return 2
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login_role,)).fetchone()
            if not exists:
                conn.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE rag_app").format(
                        sql.Identifier(login_role), sql.Literal(password)
                    )
                )
                print(f"created login role {login_role}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
