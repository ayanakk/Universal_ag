"""FastAPI application entry point.

Loads environment variables from .env, mounts the API router, and
runs via uvicorn on the configured port (default 3001, matching the
existing Vite proxy).
"""

from __future__ import annotations

import os
import sys
import asyncio

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from dotenv import load_dotenv

# Load .env before any service code reads os.getenv
load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from server import db
from server.dub_routes import router as dub_router
from server.project_routes import router as project_router
from server.routes import router

app = FastAPI(title="Video Translator API")

db.init_db()
db.fail_interrupted_jobs()
db.fail_interrupted_analyses()

# CORS — allow the Vite dev server
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount API routes
app.include_router(router)
app.include_router(project_router)
app.include_router(dub_router)

# Serve the built frontend in production
client_dist = os.path.join(os.path.dirname(__file__), "..", "client", "dist")
if os.path.isdir(client_dist):
    app.mount("/", StaticFiles(directory=client_dist, html=True))


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "3001"))
    uvicorn.run("server.main:app", host="0.0.0.0", port=port, reload=True)
