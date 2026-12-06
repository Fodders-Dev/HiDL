"""Typed aiohttp web.AppKey definitions for HiDL MCP & webhook app."""

from __future__ import annotations

from typing import Any, Optional

from aiohttp import web
import aiosqlite

from config import DeskIntegrationSettings, MCPSettings

DB_CONN_KEY = web.AppKey("db_conn", aiosqlite.Connection)
DESK_DB_PATH_KEY = web.AppKey("desk_database_path", Optional[str])
DESK_SETTINGS_KEY = web.AppKey("desk_settings", DeskIntegrationSettings)
MCP_SETTINGS_KEY = web.AppKey("mcp_settings", MCPSettings)
MCP_CSRF_KEY = web.AppKey("mcp_csrf_key", bytes)
MCP_SHUTTING_DOWN_KEY = web.AppKey("mcp_shutting_down", bool)
MCP_TELEGRAM_BOT_KEY = web.AppKey("mcp_telegram_bot", Any)
