#!/usr/bin/env python3
"""Create a compressed server-side backup and optionally download it."""
import argparse
import getpass
import os
from pathlib import Path, PurePosixPath

import paramiko

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("DEPLOY_HOST", "47.100.26.181"))
    parser.add_argument("--ssh-user", default=os.getenv("DEPLOY_SSH_USER", "root"))
    parser.add_argument("--download", action="store_true", help="Download the backup to local backups/")
    args = parser.parse_args()
    password = os.getenv("SERVER_PASSWORD") or getpass.getpass(f"{args.ssh_user}@{args.host} password: ")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(args.host, username=args.ssh_user, password=password, timeout=15)
    try:
        _stdin, stdout, stderr = client.exec_command("/opt/yicun/scripts/backup_database.sh", timeout=120)
        output = stdout.read().decode().strip()
        error = stderr.read().decode().strip()
        code = stdout.channel.recv_exit_status()
        if code != 0:
            raise RuntimeError(error or f"Backup failed with exit code {code}")
        remote_path = output.splitlines()[-1]
        print(f"Server backup created: {remote_path}")
        if args.download:
            local_dir = ROOT / "backups"
            local_dir.mkdir(exist_ok=True)
            local_path = local_dir / PurePosixPath(remote_path).name
            with client.open_sftp() as sftp:
                sftp.get(remote_path, str(local_path))
            print(f"Downloaded: {local_path}")
    finally:
        client.close()


if __name__ == "__main__":
    main()
