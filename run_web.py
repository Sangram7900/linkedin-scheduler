import os

from app.logging_setup import setup_logging
from app.web import create_app

if __name__ == "__main__":
    setup_logging("web")
    create_app().run(host=os.environ.get("HOST", "127.0.0.1"),
                     port=int(os.environ.get("PORT", "5000")))
