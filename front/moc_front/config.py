"""Settings read from the environment."""
import os

MOC_HOSTNAME = os.environ.get("MOC_HOSTNAME")
MOC_DEFAULT_DOMAIN = os.environ.get("MOC_DEFAULT_DOMAIN")
# Webmail has its own hostname, so a page there cannot reach the setup pages'
# sign-in. mocmail sets it; the default is webmail. plus the mail hostname's parent.
MOC_WEBMAIL_HOSTNAME = os.environ.get("MOC_WEBMAIL_HOSTNAME") or (
    "webmail." + MOC_HOSTNAME.partition(".")[2] if MOC_HOSTNAME else None
)
STALWART_URL = os.environ.get("STALWART_URL")
STALWART_ADMIN_USER = os.environ.get("STALWART_ADMIN_USER")
STALWART_ADMIN_SECRET = os.environ.get("STALWART_ADMIN_SECRET")
MOC_SECRET_KEY = os.environ.get("MOC_SECRET_KEY")
MOC_DB = os.environ.get("MOC_DB")
MOC_POSTMASTER_SECRET = os.environ.get("MOC_POSTMASTER_SECRET")
