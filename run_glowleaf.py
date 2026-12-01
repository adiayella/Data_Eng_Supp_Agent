"""Glowleaf creator outreach dashboard: http://localhost:8770 (monitor runs in the background)."""
import logging

import uvicorn

from glowleaf.api import create_app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    uvicorn.run(create_app(), host="127.0.0.1", port=8770, log_level="info")
