"""Filesystem locations, anchored to the repo root rather than the cwd."""

from __future__ import annotations

import os

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Overridable so tests can point at a scratch directory.
DATA_DIR = os.getenv("UNIVERSAL_AG_DATA_DIR") or os.path.join(BASE_DIR, "data")
PROJECTS_DIR = os.getenv("UNIVERSAL_AG_PROJECTS_DIR") or os.path.join(BASE_DIR, "projects")
DB_PATH = os.path.join(DATA_DIR, "app.db")

# Legacy, project-less locations.
OUTPUT_DIR = os.path.join(BASE_DIR, "output")


def project_dir(project_id: str) -> str:
    return os.path.join(PROJECTS_DIR, project_id)


def project_output_dir(project_id: str, job_id: str) -> str:
    return os.path.join(project_dir(project_id), "output", job_id)
