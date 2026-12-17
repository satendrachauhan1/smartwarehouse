"""WSGI entry point for production servers (for example, Gunicorn)."""
from api.app import app

__all__ = ["app"]
