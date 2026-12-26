"""Constants for the Lotte Castle smart home energy integration."""

from datetime import timedelta
from enum import StrEnum
import logging
from zoneinfo import ZoneInfo

DOMAIN = "lottecastle_energy"
LOGGER = logging.getLogger(__package__)

CONF_APT_CODE = "apt_code"
DEFAULT_APT_CODE = "81"

UPDATE_INTERVAL = timedelta(minutes=30)

# The site reports months without a year, in Korean local time.
SITE_TZ = ZoneInfo("Asia/Seoul")

DATA_SESSION = f"{DOMAIN}_session"


class AdditionalMeter(StrEnum):
    """Meter contents types that use the electricity session."""

    HEATING = "HEATING"
    WATER = "WATER"
    HOT_WATER = "HOTWATER"
