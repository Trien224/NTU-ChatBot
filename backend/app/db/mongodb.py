"""Asynchronous MongoDB connection and lifecycle management using Motor.

Provides connection pooling, graceful shutdown, active event loop re-attachment,
and health check diagnostics for MongoDB Atlas and local MongoDB instances.
"""
import asyncio
import logging
import time
from typing import Any, Dict, Optional
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from app.core.config import settings

logger = logging.getLogger(__name__)


class MongoDBManager:
    """Manages asynchronous MongoDB connection lifecycle, client state, and health checking."""

    def __init__(self) -> None:
        self.client: Optional[AsyncIOMotorClient] = None
        self.db: Optional[AsyncIOMotorDatabase] = None

    async def connect(
        self,
        uri: Optional[str] = None,
        db_name: Optional[str] = None,
        timeout_ms: int = 5000,
    ) -> AsyncIOMotorDatabase:
        """Establish asynchronous connection to MongoDB and ping the server.

        Args:
            uri: Optional MongoDB connection URI. Defaults to settings.MONGODB_URI.
            db_name: Optional database name. Defaults to settings.DB_NAME.
            timeout_ms: Server selection timeout in milliseconds.

        Returns:
            AsyncIOMotorDatabase: The connected database instance.
        """
        target_uri = uri or settings.MONGODB_URI
        target_db_name = db_name or settings.DB_NAME

        masked_uri = target_uri.split("@")[-1] if "@" in target_uri else target_uri
        logger.info("Connecting to MongoDB at: %s", masked_uri)

        client = AsyncIOMotorClient(
            target_uri,
            serverSelectionTimeoutMS=timeout_ms,
        )

        # Verify connection responsiveness via admin ping command
        try:
            await client.admin.command("ping")
        except Exception:
            try:
                client.close()
            except Exception:
                pass
            self.client = None
            self.db = None
            raise

        self.client = client
        self.db = self.client[target_db_name]
        logger.info("Successfully connected to MongoDB database: '%s'", target_db_name)
        return self.db

    async def close(self) -> None:
        """Gracefully terminate client connection pool and release resources."""
        if self.client:
            logger.info("Closing MongoDB connection pool...")
            try:
                self.client.close()
            except Exception as exc:
                logger.debug("Error while closing MongoDB client: %s", exc)
            self.client = None
            self.db = None
            logger.info("MongoDB connection closed.")

    async def health_check(self, timeout_seconds: float = 2.0) -> Dict[str, Any]:
        """Perform ping command to inspect MongoDB server responsiveness and latency.

        Args:
            timeout_seconds: Maximum time to wait for ping response in seconds.

        Returns:
            Dict[str, Any]: Health status dictionary with latency, database name, and status.
        """
        if self.client is None:
            return {
                "status": "degraded",
                "database": "disconnected",
                "message": "MongoDB client is not connected",
                "database_name": settings.DB_NAME,
            }

        start_time = time.perf_counter()
        try:
            # Reconnect or reattach client loop if needed
            get_database()
            await asyncio.wait_for(
                self.client.admin.command("ping"),
                timeout=timeout_seconds,
            )
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            return {
                "status": "healthy",
                "database": "connected",
                "latency_ms": round(latency_ms, 2),
                "database_name": settings.DB_NAME,
            }
        except Exception as exc:
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            logger.warning("MongoDB health check ping failed: %s", exc)
            return {
                "status": "degraded",
                "database": "disconnected",
                "latency_ms": round(latency_ms, 2),
                "error": str(exc),
                "database_name": settings.DB_NAME,
            }

    def get_database(self) -> AsyncIOMotorDatabase:
        """Retrieve the active MongoDB database instance, reattaching to the current loop if needed.

        Returns:
            AsyncIOMotorDatabase: Connected Motor database instance.
        """
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        needs_new_client = False
        if self.client is None or self.db is None:
            needs_new_client = True
        else:
            try:
                get_io_loop = getattr(self.client, "get_io_loop", None)
                if callable(get_io_loop):
                    client_loop = get_io_loop()
                    if isinstance(client_loop, asyncio.AbstractEventLoop):
                        if client_loop.is_closed() or (current_loop and client_loop is not current_loop):
                            needs_new_client = True
            except Exception:
                needs_new_client = True

        if needs_new_client:
            if self.client is not None:
                try:
                    self.client.close()
                except Exception:
                    pass
            self.client = AsyncIOMotorClient(
                settings.MONGODB_URI,
                serverSelectionTimeoutMS=5000,
            )
            self.db = self.client[settings.DB_NAME]
        elif self.db.name != settings.DB_NAME:
            self.db = self.client[settings.DB_NAME]

        return self.db


# Global singleton MongoDB manager
mongo_manager: MongoDBManager = MongoDBManager()


# Module-level convenience functions
async def connect_to_mongo() -> None:
    """Initialize connection to MongoDB Atlas or local MongoDB instance."""
    await mongo_manager.connect()


async def close_mongo_connection() -> None:
    """Gracefully close the MongoDB client connection pool."""
    await mongo_manager.close()


def get_database() -> AsyncIOMotorDatabase:
    """Retrieve the active MongoDB database instance."""
    return mongo_manager.get_database()


async def check_mongo_health(timeout_seconds: float = 2.0) -> Dict[str, Any]:
    """Perform health check on MongoDB connection and measure latency."""
    return await mongo_manager.health_check(timeout_seconds=timeout_seconds)


async def is_mongo_healthy(timeout_seconds: float = 2.0) -> bool:
    """Check if MongoDB is connected and responding to ping."""
    result = await check_mongo_health(timeout_seconds=timeout_seconds)
    return result.get("status") == "healthy"
