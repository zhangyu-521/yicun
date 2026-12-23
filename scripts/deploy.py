#!/usr/bin/env python3
"""Build and deploy the current project to the existing Yicun server."""
import argparse
import getpass
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

import paramiko

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "app"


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("all", "backend", "frontend"), default="all")
    parser.add_argument("--host", default=os.getenv("DEPLOY_HOST", "47.100.26.181"))
    parser.add_argument("--ssh-user", default=os.getenv("DEPLOY_SSH_USER", "root"))
    parser.add_argument("--api-base-url", default=os.getenv("VITE_API_BASE_URL"))
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()

    include_backend = args.target in ("all", "backend")
    include_frontend = args.target in ("all", "frontend")
    api_base_url = args.api_base_url or f"http://{args.host}"

    if include_backend and not args.skip_tests:
        run_local([str(backend_python()), "-m", "pytest"], cwd=BACKEND)
    if include_frontend:
        environment = os.environ.copy()
        environment["VITE_API_BASE_URL"] = api_base_url.rstrip("/")
        npm = "npm.cmd" if os.name == "nt" else "npm"
        run_local([npm, "run", "build"], cwd=FRONTEND, env=environment)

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
        print("\nDeployment completed successfully.", flush=True)
    finally:
        client.close()


if __name__ == "__main__":
    main()
