"""Environment-specific Flask configuration."""
import os


class BaseConfig:
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    SESSION_COOKIE_SECURE = False


class ProductionConfig(BaseConfig):
    DEBUG = False
    SESSION_COOKIE_SECURE = True


def load_config(app, environment=None):
    """Apply the selected configuration and require an explicit production key."""
    environment = (environment or os.environ.get("SMARTWARE_ENV", "development")).lower()
    if environment == "production":
        app.config.from_object(ProductionConfig)
        secret_key = os.environ.get("SMARTWARE_SECRET_KEY")
        if not secret_key or len(secret_key) < 32:
            raise RuntimeError("SMARTWARE_SECRET_KEY must be set to a random value of at least 32 characters in production.")
        app.config["SECRET_KEY"] = secret_key
        app.config["ENVIRONMENT"] = "production"
    elif environment in {"development", "testing"}:
        app.config.from_object(DevelopmentConfig)
        if environment == "testing":
            app.config["TESTING"] = True
        app.config["SECRET_KEY"] = os.environ.get("SMARTWARE_SECRET_KEY") or os.urandom(32)
        app.config["ENVIRONMENT"] = environment
    else:
        raise RuntimeError("SMARTWARE_ENV must be either 'development' or 'production'.")
    return app.config
