import datetime

APP_TZ = datetime.UTC

REST_IGNORED = {"ignored": 1}
REST_SUCCESS = {"success": 1}

DATETIME_OBJ = "datetime_obj"
UID = "uid"
URL = "url"
TITLE = "title"

TTP = "ttp"
IOC = "ioc"

# The tag of the original_html row which records that the end of a report was left out
CUT_OFF_TAG = "cut-off"
# Shown on a report, and on its PDF, when that happened
CUT_OFF_NOTE = (
    "The end of this report is missing: it was longer than Thread's sentence limit, so only the first part was "
    "analysed. Check the source for the rest."
)
