"""Production server entry point, e.g. waitress-serve --listen=127.0.0.1:8080 tide.wsgi:app."""
from .app import from_env

app = from_env()
