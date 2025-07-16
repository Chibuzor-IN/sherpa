import os

ENVIRONMENT = os.environ["SHERPA_ENVIRONMENT"]

if ENVIRONMENT == "dev":
    SETTINGS_MODULE = "webserver.settings.dev"
elif ENVIRONMENT == "staging":
    SETTINGS_MODULE = "webserver.settings.staging"
elif ENVIRONMENT == "prod":
    SETTINGS_MODULE = "webserver.settings.prod"
elif ENVIRONMENT == "test":
    SETTINGS_MODULE = "webserver.settings.test"
elif ENVIRONMENT == "local":
    SETTINGS_MODULE = "webserver.settings.local"
else:
    assert False, f"Invalid ENVIRONMENT({ENVIRONMENT})"
