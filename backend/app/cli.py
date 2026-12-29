"""
Command-line helpers.

    python -m app.cli hash-password     prints the ADMIN_PASSWORD_HASH line for .env
"""

import getpass
import sys

from app.services.auth import hash_password


def main() -> int:
    if sys.argv[1:] != ["hash-password"]:
        print(__doc__)
        return 2
    password = getpass.getpass("Panel password (at least 12 characters): ")
    if len(password) < 12:
        print("Too short: use at least 12 characters.")
        return 1
    if getpass.getpass("Repeat it: ") != password:
        print("The passwords do not match.")
        return 1
    print("\nAdd this line to .env:\n")
    print(f"ADMIN_PASSWORD_HASH={hash_password(password)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
