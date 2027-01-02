"""Constants for the Open ERZ integration."""

DOMAIN = "openerz"

INTEGRATION_TITLE = "Open ERZ"

CONF_ZIP = "zip"
CONF_WASTE_TYPE = "waste_type"

DEFAULT_WASTE_TYPE = "waste"

# Postcodes of the city of Zurich, as listed by
# https://openerz.metaodi.ch/api/parameter/areas?region=zurich
ZIP_CODES = [
    8001,
    8002,
    8003,
    8004,
    8005,
    8006,
    8008,
    8032,
    8037,
    8038,
    8041,
    8044,
    8045,
    8046,
    8047,
    8048,
    8049,
    8050,
    8051,
    8052,
    8053,
    8055,
    8057,
    8064,
]

# Waste types with collection dates in the city of Zurich, with the names used
# for entry titles (matching the selector labels in strings.json)
WASTE_TYPE_NAMES = {
    "cardboard": "Cardboard",
    "mobile": "Mobile recycling center",
    "organic": "Organic waste",
    "paper": "Paper",
    "special": "Special waste",
    "waste": "Waste",
}
