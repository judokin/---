"""Switch this existing deployment to the operator-requested HTTP :8765 entry.

Run as root from an allowlisted upload directory. Preserves the existing secret,
database configuration and accounts. Backs up changed files and rolls back a
failed service/Nginx check. This is not a general-purpose installer.
"""

import grp
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from urllib.request import ProxyHandler, Request, build_opener


def run(*args):
    subprocess.run(args, check=True)


def atomic_write(path, content, mode, gid=0):
    descriptor, temporary = tempfile.mkstemp(prefix=".image-manager-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
        os.chown(temporary, 0, gid)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def probe(port):
    opener = build_opener(ProxyHandler({}))
    for attempt in range(15):
        try:
            request = Request(f"http://127.0.0.1:{port}/api/health",
                              headers={"Host": "118.178.190.98:8765"})
            with opener.open(request, timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError(f"Health check failed on port {port}.")


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run as root on the existing deployment server.")
    os.umask(0o077)
    source = Path(__file__).resolve().parents[3] / "image_version_manager"
    release = Path("/opt/image-manager/current").resolve(strict=True)
    if release.parent != Path("/opt/image-manager/releases"):
        raise SystemExit("Unexpected release location; refusing changes.")
    security = release / "image_manager_security.py"
    environment = Path("/etc/image-manager/service.env")
    nginx = Path("/etc/nginx/conf.d/image-manager.conf")
    override = Path("/etc/systemd/system/image-manager.service.d/public-http.conf")
    if nginx.exists() or override.exists():
        raise SystemExit("Entry configuration already exists; inspect before updating.")
    for path in (security, environment, source / "image_manager_security.py",
                 source / "deploy/image-manager/image-manager-http.nginx.conf",
                 source / "deploy/image-manager/image-manager-http.override.conf"):
        if not path.is_file():
            raise SystemExit(f"Required file missing: {path}")
    overrides = {
        "IMAGE_MANAGER_PUBLIC_ORIGIN": "http://118.178.190.98:8765",
        "IMAGE_MANAGER_ALLOW_INSECURE_HTTP": "1",
    }
    lines = environment.read_text(encoding="utf-8").splitlines()
    lines = [line for line in lines if line.partition("=")[0] not in overrides]
    lines.extend(f"{key}={value}" for key, value in overrides.items())
    group_id = grp.getgrnam("image-manager").gr_gid
    backup_root = Path("/var/backups/image-manager")
    backup_root.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix="http-8765-", dir=backup_root))
    shutil.copy2(security, backup / "image_manager_security.py")
    shutil.copy2(environment, backup / "service.env")
    override.parent.mkdir(mode=0o755, exist_ok=True)
    try:
        atomic_write(security, (source / "image_manager_security.py").read_bytes(), 0o640, group_id)
        atomic_write(environment, ("\n".join(lines) + "\n").encode(), 0o600)
        atomic_write(override, (source / "deploy/image-manager/image-manager-http.override.conf").read_bytes(), 0o644)
        atomic_write(nginx, (source / "deploy/image-manager/image-manager-http.nginx.conf").read_bytes(), 0o644)
        run("nginx", "-t")
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", "image-manager")
        probe(8766)
        run("systemctl", "reload", "nginx")
        probe(8765)
    except Exception:
        # Only these newly created entry files are removed; no business files.
        # A failed rollback command must not skip the remaining recovery steps
        # or replace the original deployment exception.
        recovery = (
            ("remove new Nginx entry", lambda: nginx.unlink(missing_ok=True)),
            ("remove new service override", lambda: override.unlink(missing_ok=True)),
            ("restore application", lambda: atomic_write(security, (backup / "image_manager_security.py").read_bytes(), 0o640, group_id)),
            ("restore environment", lambda: atomic_write(environment, (backup / "service.env").read_bytes(), 0o600)),
            ("validate Nginx", lambda: run("nginx", "-t")),
            ("reload Nginx", lambda: run("systemctl", "reload", "nginx")),
            ("reload service unit", lambda: run("systemctl", "daemon-reload")),
            ("restart application", lambda: run("systemctl", "restart", "image-manager")),
            ("verify original listener", lambda: probe(8765)),
        )
        errors = []
        for name, action in recovery:
            try:
                action()
            except Exception as error:
                errors.append(f"{name}: {type(error).__name__}")
        result = "original entry restored" if not errors else "manual recovery required: " + "; ".join(errors)
        print(f"HTTP deployment failed; {result}. Backup: {backup}")
        raise
    print(f"HTTP entry ready locally on :8765; backend remains loopback :8766. Backup: {backup}")


if __name__ == "__main__":
    main()
