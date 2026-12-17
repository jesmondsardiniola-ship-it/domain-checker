"""
Domain Checker Pro v3 – Workbook→Sheet Architecture
Entry point: Flask app with workbook-scoped Excel storage.
"""
from __future__ import annotations

import os
from flask import Flask, render_template
from routes.api_routes import api_bp


def create_app() -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")

    base_dir = os.path.abspath(os.path.dirname(__file__))
    data_folder = os.environ.get("DATA_FOLDER", os.path.join(base_dir, "data"))
    os.makedirs(data_folder, exist_ok=True)

    app.config["DATA_FOLDER"] = data_folder
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB upload limit

    app.register_blueprint(api_bp, url_prefix="/api")

    @app.route("/")
    def index():
        return render_template("index.html")

    @app.route("/analytics")
    def analytics_page():
        return render_template("analytics_dashboard.html")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=3055, debug=True)