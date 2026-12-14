"""Run the whole system against the fake LinkedIn: no LinkedIn app needed.

    python demo.py      then open http://localhost:5000  (password: demo)
"""
import os
import shutil
import subprocess
import sys
import time

from cryptography.fernet import Fernet

shutil.rmtree("data/demo", ignore_errors=True)
env = dict(os.environ,
           APP_PASSWORD="demo", APP_SECRET_KEY="demo-only-secret",
           APP_ENCRYPTION_KEY=Fernet.generate_key().decode(),
           APP_BASE_URL="http://localhost:5000", PORT="5000",
           DATABASE_PATH="data/demo/scheduler.db",
           LINKEDIN_CLIENT_ID="demo-client", LINKEDIN_CLIENT_SECRET="demo-secret",
           LINKEDIN_AUTH_BASE="http://localhost:5001", LINKEDIN_API_BASE="http://localhost:5001",
           RETRY_BASE_SECONDS="10", WORKER_POLL_SECONDS="2")

processes = [subprocess.Popen([sys.executable, script], env=env)
             for script in ("fake_linkedin.py", "run_web.py", "run_worker.py")]
print("\nApp: http://localhost:5000 (password: demo)\n"
      "Fake LinkedIn feed: http://localhost:5001\nPress Ctrl+C to stop.\n")
try:
    while all(p.poll() is None for p in processes):
        time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    for p in processes:
        p.terminate()
