# app.py
from __future__ import annotations
import logging
from flask import Flask, jsonify

from config import PORT, DEBUG
from migrate import apply_migration
from logging_conf import configure_logging
from middleware import install_middleware

def create_app() -> Flask:
    # Configure logs first so all startup logs are JSON
    configure_logging("INFO")

    app = Flask(__name__)

    # Install request ID + timing middleware
    install_middleware(app)

    # Run schema migration/init once at boot
    try:
        apply_migration()
    except Exception as e:
        logging.getLogger("app").error("Migration failed: %s", e, exc_info=True)

    # Inline healthz (cheap liveness)
    @app.get("/healthz-inline")
    def healthz_inline():
        return jsonify({"ok": True})

    # Register blueprints
    try:
        from routes.health import bp as health_bp
        app.register_blueprint(health_bp)
    except Exception as e:
        logging.getLogger("app").warning("Health blueprint not registered: %s", e)

    try:
        from routes.webhooks import bp as webhooks_bp
        app.register_blueprint(webhooks_bp)
    except Exception as e:
        logging.getLogger("app").warning("Webhooks blueprint not registered: %s", e)

    return app

app = create_app()

if __name__ == "__main__":
    # Dev server (use gunicorn in prod, see Dockerfile/compose)
    app.run(host="0.0.0.0", port=PORT, debug=DEBUG)
