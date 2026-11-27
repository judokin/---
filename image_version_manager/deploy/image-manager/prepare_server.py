"""One-time preparation on the explicitly selected Linux server. Never prints secrets.

Run as root from an uploaded, private allowlisted release archive. Does not
start services, edit Nginx, create database tables, or create application users.
"""

import argparse
import grp
import os
from pathlib import Path
import pwd
import secrets
import shutil
import subprocess


FILES = (
    "image_version_manager_server.py", "image_manager_security.py",
    "image_manager_auth.py", "image_manager_versions.py", "image_version_manager.html",
    "image_manager_login.html", "image_manager_admin.html",
    "pg_set_excel_by_skc_size.py", "pg_v2_set_excel_by_skc_size.py", "requirements-image-manager.txt",
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run as root on the deployment server.")
    if not args.release or any(c not in "0123456789-" for c in args.release):
        parser.error("Release must be a timestamp containing digits and hyphens.")
    package_root = Path(__file__).resolve().parents[2]
    project_root = package_root.parent
    for name in (*FILES, "pg.config"):
        candidate = project_root / name if name in {"pg.config", "pg_set_excel_by_skc_size.py", "pg_v2_set_excel_by_skc_size.py"} else package_root / name
        if not candidate.is_file():
            parser.error(f"Missing required release file: {name}")
    app_dir = Path("/opt/image-manager")
    release = app_dir / "releases" / args.release
    config_dir = Path("/etc/image-manager")
    if release.exists() or (app_dir / "current").exists() or config_dir.exists():
        parser.error("Existing deployment found; refusing to overwrite it with first-install setup.")
    try:
        pwd.getpwnam("image-manager")
    except KeyError:
        subprocess.run(["useradd", "--system", "--user-group", "--home-dir", "/var/lib/image-manager",
                        "--shell", "/usr/sbin/nologin", "image-manager"], check=True)
    group_id = grp.getgrnam("image-manager").gr_gid
    release.mkdir(parents=True, mode=0o750)
    for directory in (app_dir, app_dir / "releases", release):
        os.chown(directory, 0, group_id)
        os.chmod(directory, 0o750)
    for name in FILES:
        target = release / name
        origin = project_root / name if name in {"pg_set_excel_by_skc_size.py", "pg_v2_set_excel_by_skc_size.py"} else package_root / name
        shutil.copyfile(origin, target)
        os.chown(target, 0, group_id)
        os.chmod(target, 0o640)
    config_dir.mkdir(mode=0o750)
    os.chown(config_dir, 0, group_id)
    os.chmod(config_dir, 0o750)
    db_config = config_dir / "pg.config"
    descriptor = os.open(db_config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(descriptor, "wb") as output, (project_root / "pg.config").open("rb") as original:
        shutil.copyfileobj(original, output)
    os.chown(db_config, 0, group_id)
    os.chmod(db_config, 0o640)
    content = "\n".join((
        "IMAGE_MANAGER_PG_CONFIG=/etc/image-manager/pg.config",
        "IMAGE_MANAGER_PUBLIC_ORIGIN=https://118.178.190.98:8443",
        "IMAGE_MANAGER_TRUSTED_HOSTS=118.178.190.98,127.0.0.1,localhost",
        "IMAGE_MANAGER_TRUSTED_PROXY_IPS=127.0.0.1,::1",
        "IMAGE_MANAGER_SECRET_KEY=" + secrets.token_urlsafe(48), "",
    ))
    descriptor = os.open(config_dir / "service.env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        output.write(content)
    (app_dir / "current").symlink_to(release, target_is_directory=True)
    print(f"Prepared release {release}; database credentials and session secret are protected.")


if __name__ == "__main__":
    main()
