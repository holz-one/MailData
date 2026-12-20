import gc
from flask import Flask
from maildata.config import SECRET_KEY
from maildata.db import init_db
from maildata.routes.main import main_bp
from maildata.routes.search import search_bp
from maildata.routes.accounts import accounts_bp
from maildata.routes.server_browser import server_browser_bp
from maildata.routes.lakehouse import lakehouse_bp


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = SECRET_KEY

    # Ensure database tables exist
    init_db()

    # Register Blueprints
    app.register_blueprint(main_bp)
    app.register_blueprint(search_bp)
    app.register_blueprint(accounts_bp)
    app.register_blueprint(server_browser_bp)
    app.register_blueprint(lakehouse_bp)

    @app.context_processor
    def mail_words():
        """What every page can use: the categories, and where mail is saved."""
        from maildata import categories, config

        return {
            "mail_categories": [(c, categories.LOOKS[c][0]) for c in categories.CATEGORIES],
            "category_labels": {c: look[0] for c, look in categories.LOOKS.items()},
            "unsorted": categories.UNSORTED,
            "save_label": "Save to Warehouse" if config.DATABASE == "ducklake" else "Save to this computer",
        }

    @app.teardown_appcontext
    def cleanup_resources(exception=None):
        gc.collect()

    return app
