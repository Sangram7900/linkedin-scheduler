from app.config import load_config
from app.crypto import Cipher
from app.db import connect, init_db
from app.linkedin import LinkedInClient
from app.logging_setup import setup_logging
from app.worker import Worker

if __name__ == "__main__":
    setup_logging("worker")
    config = load_config()
    init_db(config.database_path)
    worker = Worker(connect(config.database_path), config, Cipher(config.encryption_key),
                    LinkedInClient(config))
    try:
        worker.run_forever()
    except KeyboardInterrupt:
        pass
