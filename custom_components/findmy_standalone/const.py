"""Constants."""

from pathlib import Path

DOMAIN = "findmy_standalone"
VENDOR = str(Path(__file__).parent / "vendor")

CONF_ACCESSORIES = "accessories"
CONF_INTERVAL = "interval"
CONF_REMEMBER = "remember_password"
CONF_SESSION = "session"

DEFAULT_INTERVAL = 30
MIN_INTERVAL = 15
MAX_INTERVAL = 1440
