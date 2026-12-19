"""Constants for the Wevolor Control for Levolor Motorized Blinds integration."""

DOMAIN = "wevolor"
CONFIG_HOST = "host"
CONFIG_NAME = "name"
CONFIG_CHANNELS = "channel_count"
CONFIG_CHANNEL_1 = "channel_1"
CONFIG_CHANNEL_2 = "channel_2"
CONFIG_CHANNEL_3 = "channel_3"
CONFIG_CHANNEL_4 = "channel_4"
CONFIG_CHANNEL_5 = "channel_5"
CONFIG_CHANNEL_6 = "channel_6"
CONFIG_CHANNEL_ = "channel_"

CONFIG_TILT = "support_tilt"
OPTION_EXPERIMENTAL_POSITIONING = "experimental_positioning"
OPTION_FULL_TRAVEL_TIME_SECS = "full_travel_time_secs"
OPTION_TREAT_FAVORITE_AS_CLOSED = "treat_favorite_as_closed"
DEFAULT_EXPERIMENTAL_POSITIONING = False
DEFAULT_TREAT_FAVORITE_AS_CLOSED = False

CALIBRATION_TARGET_POSITION = 50
CALIBRATION_TOLERANCE = 5
CALIBRATION_SETTLE_SECONDS = 1.0
# How long calibration waits, after a move's travel time, for the cover to
# confirm it settled (e.g. a timed stop queued behind other hub commands: a
# stop with its retry can take ~20 s against an unresponsive hub).
CALIBRATION_STOP_WAIT_SECS = 30.0
CALIBRATION_STOP_POLL_SECS = 0.5
