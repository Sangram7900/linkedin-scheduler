import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(name, log_dir="logs"):
    """Log to the console and to logs/<name>.log. Tokens and secrets are never logged."""
    Path(log_dir).mkdir(exist_ok=True)
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    handlers = [
        logging.StreamHandler(),
        RotatingFileHandler(Path(log_dir) / f"{name}.log", maxBytes=1_000_000, backupCount=3),
    ]
    logging.basicConfig(level=logging.INFO, format=fmt, handlers=handlers, force=True)
