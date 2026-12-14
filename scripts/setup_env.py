"""Create .env with fresh random secrets."""
import secrets
from pathlib import Path

from cryptography.fernet import Fernet

root = Path(__file__).resolve().parent.parent
target = root / ".env"
if target.exists():
    raise SystemExit(".env already exists; not overwriting it.")

password = secrets.token_urlsafe(12)
text = (root / ".env.example").read_text()
for name, value in (("APP_PASSWORD", password),
                    ("APP_SECRET_KEY", secrets.token_urlsafe(48)),
                    ("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())):
    text = text.replace(f"\n{name}=\n", f"\n{name}={value}\n")
target.write_text(text)
target.chmod(0o600)
print(f"Created .env\nYour app password: {password}")
