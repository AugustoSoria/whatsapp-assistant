"""
Stores the production .env in SSM Parameter Store (SecureString /whatsapp-assistant/env).

    backend\\.venv\\Scripts\\python infra\\push_env.py --site https://dxxxx.cloudfront.net

It starts from your local .env and sets what changes in production (HTTPS cookies, the visitor IP from
CloudFront, the Twilio webhook URL). Nothing secret is printed. The admin password for production is new:
it is written to backend/data/admin-password-production.txt (ignored by git) and only its hash goes to SSM.
"""

import argparse
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.services.auth import hash_password  # noqa: E402

PARAMETER = "/whatsapp-assistant/env"
ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", required=True, help="CloudFront URL, e.g. https://d123.cloudfront.net")
    parser.add_argument("--region", default="us-east-1")
    args = parser.parse_args()
    site = args.site.rstrip("/")

    env = read_env(ROOT / ".env")
    password = "-".join("".join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(4))
    env.update(
        COOKIE_SECURE="true",
        CLIENT_IP_HEADER="CloudFront-Viewer-Address",
        ADMIN_PASSWORD_HASH=hash_password(password),
    )
    if env.get("TWILIO_ACCOUNT_SID"):
        env["TWILIO_WEBHOOK_URL"] = f"{site}/webhooks/twilio"
    content = "".join(f"{key}={value}\n" for key, value in env.items() if value)

    # The value goes through a temporary file, so it never appears in a command line.
    with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False, encoding="utf-8") as handle:
        handle.write(content)
        temp = Path(handle.name)
    try:
        subprocess.run(
            ["aws", "ssm", "put-parameter", "--region", args.region, "--name", PARAMETER, "--type", "SecureString",
             "--overwrite", "--value", f"file://{temp.as_posix()}"],
            check=True, stdout=subprocess.DEVNULL,
        )
    finally:
        temp.unlink()

    out = ROOT / "backend" / "data" / "admin-password-production.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text(f"Panel admin password for {site} (not in git):\n{password}\n", "utf-8")
    print(f"Stored {PARAMETER} with: {', '.join(sorted(k for k, v in env.items() if v))}")
    print(f"Production admin password written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
