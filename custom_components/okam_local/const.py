"""Constants for the O-KAM Local integration."""

DOMAIN = "okam_local"
MANUFACTURER = "O-KAM / EVERSECU (local control)"

CONF_HOST = "host"
CONF_OWNER_PASSWORD = "owner_password"
CONF_USER_ID = "user_id"
CONF_LOGIN_TOKEN = "login_token"
CONF_DEVICE_PASSWORD = "device_password"
CONF_VUID = "vuid"
CONF_TRANSPORT_UID = "transport_uid"
CONF_NAME = "name"
CONF_RTSP_PASSWORD = "rtsp_password"
CONF_GO2RTC_URL = "go2rtc_url"

DEFAULT_DEVICE_PASSWORD = "888888"
DEFAULT_AREA = "3"

POLL_INTERVAL_SECONDS = 30
DEFAULT_GO2RTC_URL = ""  # opt-in only; blank uses HA's built-in stream engine
