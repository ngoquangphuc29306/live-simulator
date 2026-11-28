"""Pytest configuration: psycopg async (AsyncPostgresSaver) requires SelectorEventLoop on Windows."""
import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
