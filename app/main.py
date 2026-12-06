"""Main application entry point for Question Paper Generator."""

import logging
import sys

import uvicorn

from app.api import create_app

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)

logger = logging.getLogger(__name__)

app = create_app()


if __name__ == "__main__":
    from app.core.config import settings
    import asyncio
    from app.db import init_db, close_db

    async def start():
        await init_db()
        # uvicorn runs its own event loop; don't carry pooled connections over
        await close_db()
        uvicorn.run(
            "app.main:app",
            host="0.0.0.0",
            port=8000,
            reload=settings.environment == "development",
            log_level=settings.log_level.lower(),
        )

    asyncio.run(start())