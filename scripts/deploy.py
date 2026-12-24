#!/usr/bin/env python3
"""Build and deploy the current project to the existing Yicun server."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

import paramiko

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "app"
LEGACY_HTTP_HOST = "http://47.100.26.181"
NGINX_CONFIGS = {
    "nginx-zhangyu01.conf": "/etc/nginx/conf.d/app.conf",
    "nginx-ip-redirect.conf": "/etc/nginx/conf.d/yicun.conf",
}


def run_local(command, *, cwd, env=None):
    print(f"+ {' '.join(command)}", flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def backend_python() -> Path:
    relative = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
    candidate = BACKEND / relative
    return candidate if candidate.exists() else Path(sys.executable)


def create_backend_archive(path: Path) -> None:
    files = [BACKEND / name for name in ("alembic.ini", "pyproject.toml", "README.md")]
    files += list((BACKEND / "app").rglob("*.py"))
    files += [p for p in (BACKEND / "migrations").rglob("*") if p.is_file()]
    with tarfile.open(path, "w:gz") as archive:
        for file_path in files:
            archive.add(file_path, file_path.relative_to(BACKEND))


def create_frontend_archive(path: Path) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for file_path in (FRONTEND / "dist").rglob("*"):
            if file_path.is_file():
                archive.add(file_path, file_path.relative_to(FRONTEND / "dist"))


def run_remote(client, name, command, timeout=240):
    print(f"\n### {name}", flush=True)
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    output = stdout.read().decode()
    error = stderr.read().decode()
    code = stdout.channel.recv_exit_status()
    if output:
        print(output[-10000:], end="", flush=True)
    if error:
        print(error[-6000:], end="", flush=True)
    if code != 0:
        raise RuntimeError(f"{name} failed with exit code {code}")


def verify_public(base_url: str, *, expected_api: str = "", check_bundle: bool = True) -> None:
    """Verify the deployed site through its public HTTPS origin.

    Catches the exact failure mode that previously looked "deployed": the
    domain served the SPA HTML for /api/*, or the built bundle still called the
    old HTTP IP (blocked as mixed content on HTTPS pages).
    """
    base = base_url.rstrip("/")
    print(f"\n### Verify public HTTPS origin: {base}", flush=True)

    def fetch(path: str, accept: str = "application/json") -> tuple[str, bytes]:
        request = urllib.request.Request(
            base + path,
            headers={"Accept": accept, "User-Agent": "yicun-deploy-verifier/1.0"},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            content_type = response.headers.get("Content-Type", "")
            return content_type, response.read()

    try:
        content_type, body = fetch("/api/v1/health")
        if "application/json" not in content_type.lower():
            raise RuntimeError(
                f"/api/v1/health returned {content_type!r}, expected JSON; "
                "nginx /api proxy is missing or SPA fallback is swallowing it"
            )
        health = json.loads(body.decode("utf-8"))
        if health.get("status") != "ok":
            raise RuntimeError(f"/api/v1/health not ok: {health!r}")
        print(f"public health ok: {health}", flush=True)

        ct, body = fetch("/api/v1/database/health")
        if "application/json" not in ct.lower():
            raise RuntimeError(f"/api/v1/database/health returned {ct!r}, expected JSON")
        database = json.loads(body.decode("utf-8"))
        if database.get("status") != "ok":
            raise RuntimeError(f"/api/v1/database/health not ok: {database!r}")
        print(f"public database health ok: {database}", flush=True)

        if check_bundle:
            _, html = fetch("/", accept="text/html")
            text = html.decode("utf-8", errors="replace")
            scripts = re.findall(r'<script[^>]+src="([^"]+)"', text)
            if not scripts:
                raise RuntimeError("index.html has no script entry")
            for src in scripts:
                asset_url = src if src.startswith("http") else base + "/" + src.lstrip("./")
                request = urllib.request.Request(asset_url, headers={"User-Agent": "yicun-deploy-verifier/1.0"})
                with urllib.request.urlopen(request, timeout=30) as asset_response:
                    js = asset_response.read().decode("utf-8", errors="replace")
                if LEGACY_HTTP_HOST in js or "http://47.100.26.181" in js:
                    raise RuntimeError(
                        f"{src} still embeds {LEGACY_HTTP_HOST}; rebuild frontend with same-origin API"
                    )
                expected = expected_api.rstrip("/")
                if expected and expected not in js and expected != base:
                    raise RuntimeError(f"{src} does not reference configured API base {expected}")
                print(f"public bundle ok: {src} (no legacy HTTP API base)", flush=True)
    except Exception as exc:
        raise RuntimeError(f"public HTTPS verification failed for {base}: {exc}") from exc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("all", "backend", "frontend"), default="all")
    parser.add_argument("--host", default=os.getenv("DEPLOY_HOST", "47.100.26.181"))
    parser.add_argument("--ssh-user", default=os.getenv("DEPLOY_SSH_USER", "root"))
    parser.add_argument(
        "--api-base-url",
        default=os.getenv("DEPLOY_API_BASE_URL", ""),
        help="Frontend API origin; empty (default) = same-origin /api via Nginx/proxy",
    )
    parser.add_argument(
        "--public-url",
        default=os.getenv("PUBLIC_BASE_URL", "https://zhangyu01.top"),
        help="Public HTTPS URL used for post-deploy verification",
    )
    parser.add_argument(
        "--sync-nginx",
        action="store_true",
        help="Install deploy/nginx-*.conf (with backup), validate and reload Nginx",
    )
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()

    include_backend = args.target in ("all", "backend")
    include_frontend = args.target in ("all", "frontend")
    api_base_url = (args.api_base_url or "").strip().rstrip("/")

    if include_backend and not args.skip_tests:
        run_local([str(backend_python()), "-m", "pytest"], cwd=BACKEND)
    if include_frontend:
        environment = os.environ.copy()
        environment["VITE_API_BASE_URL"] = api_base_url
        npm = "npm.cmd" if os.name == "nt" else "npm"
        run_local([npm, "run", "build"], cwd=FRONTEND, env=environment)
        built_js = list((FRONTEND / "dist" / "assets").glob("*.js"))
        for asset in built_js:
            text = asset.read_text(encoding="utf-8", errors="replace")
            if LEGACY_HTTP_HOST in text:
                raise RuntimeError(
                    f"built asset {asset.name} still contains {LEGACY_HTTP_HOST}; refusing to deploy"
                )

    password = os.getenv("SERVER_PASSWORD") or getpass.getpass(f"{args.ssh_user}@{args.host} password: ")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(args.host, username=args.ssh_user, password=password, timeout=15)

    try:
        with tempfile.TemporaryDirectory(prefix="yicun-deploy-") as temporary:
            temp = Path(temporary)
            with client.open_sftp() as sftp:
                if include_backend:
                    backend_archive = temp / "backend.tar.gz"
                    create_backend_archive(backend_archive)
                    sftp.put(str(backend_archive), "/tmp/yicun-backend.tar.gz")
                    sftp.put(str(ROOT / "deploy" / "yicun-backend.service"), "/tmp/yicun-backend.service")
                    sftp.put(str(ROOT / "deploy" / "yicun-worker.service"), "/tmp/yicun-worker.service")
                    sftp.put(str(ROOT / "deploy" / "backup_database.sh"), "/tmp/backup_database.sh")
                if include_frontend:
                    frontend_archive = temp / "frontend.tar.gz"
                    create_frontend_archive(frontend_archive)
                    sftp.put(str(frontend_archive), "/tmp/yicun-frontend.tar.gz")
                if args.sync_nginx:
                    for local_name, remote_path in NGINX_CONFIGS.items():
                        source = ROOT / "deploy" / local_name
                        if not source.exists():
                            raise RuntimeError(f"missing nginx config: {source}")
                        sftp.put(str(source), f"/tmp/{local_name}")

            if include_backend:
                run_remote(
                    client,
                    "Back up database and deploy backend",
                    "set -e; "
                    "systemctl is-active mysql; "
                    "mkdir -p /opt/yicun/scripts; "
                    "install -m 755 /tmp/backup_database.sh /opt/yicun/scripts/backup_database.sh; "
                    "/opt/yicun/scripts/backup_database.sh; "
                    "tar -xzf /tmp/yicun-backend.tar.gz -C /opt/yicun/backend; "
                    "/opt/yicun/venv/bin/pip install -q /opt/yicun/backend; "
                    "install -m 644 /tmp/yicun-backend.service /etc/systemd/system/yicun-backend.service; "
                    "install -m 644 /tmp/yicun-worker.service /etc/systemd/system/yicun-worker.service; "
                    "systemctl daemon-reload; "
                    "systemctl restart yicun-backend; "
                    "systemctl enable --now yicun-worker; "
                    "systemctl restart yicun-worker; "
                    "sleep 2; systemctl is-active yicun-backend; systemctl is-active yicun-worker; "
                    "for i in 1 2 3 4 5 6 7 8 9 10; do "
                    "if curl -fsS http://127.0.0.1:8001/api/v1/health >/dev/null && "
                    "curl -fsS http://127.0.0.1:8001/api/v1/database/health >/dev/null; "
                    "then break; fi; sleep 1; done; "
                    "curl -fsS http://127.0.0.1:8001/api/v1/health; echo; "
                    "curl -fsS http://127.0.0.1:8001/api/v1/database/health; echo",
                )
            if include_frontend:
                run_remote(
                    client,
                    "Deploy frontend",
                    "set -e; "
                    "tar -xzf /tmp/yicun-frontend.tar.gz -C /var/www/yicun; "
                    "chown -R root:root /var/www/yicun; "
                    "chmod -R u=rwX,go=rX /var/www/yicun; "
                    f"curl -fsS -H 'Host: {args.host}' http://127.0.0.1/ >/dev/null",
                )
            if args.sync_nginx:
                run_remote(
                    client,
                    "Install nginx configs (backup, nginx -t, reload)",
                    "set -e; "
                    "mkdir -p /opt/yicun/backups; "
                    "ts=$(date +%Y%m%d-%H%M%S); "
                    "cp -a /etc/nginx/conf.d/app.conf /opt/yicun/backups/app.conf.$ts 2>/dev/null || true; "
                    "cp -a /etc/nginx/conf.d/yicun.conf /opt/yicun/backups/yicun.conf.$ts 2>/dev/null || true; "
                    "install -m 644 /tmp/nginx-zhangyu01.conf /etc/nginx/conf.d/app.conf; "
                    "install -m 644 /tmp/nginx-ip-redirect.conf /etc/nginx/conf.d/yicun.conf; "
                    "nginx -t; systemctl reload nginx; sleep 1; systemctl is-active nginx; "
                    "echo \"nginx config backups: /opt/yicun/backups/app.conf.$ts /opt/yicun/backups/yicun.conf.$ts\"",
                )
        if args.public_url:
            verify_public(
                args.public_url,
                expected_api=api_base_url,
                check_bundle=include_frontend,
            )
        print("\nDeployment completed successfully.", flush=True)
    finally:
        client.close()


if __name__ == "__main__":
    main()
