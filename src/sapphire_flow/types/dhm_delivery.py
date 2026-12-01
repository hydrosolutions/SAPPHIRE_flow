"""Identity of the restricted CHWRR historical delivery."""

DELIVERY_ID = "dhm-barkhk-2026-09-08"
OCTOBER_DELIVERY_ID = "dhm-barkhk-2026-10-04"
RESTRICTED_DELIVERY_IDS = frozenset({DELIVERY_ID, OCTOBER_DELIVERY_ID})
OCTOBER_DISCHARGE_CODES = frozenset(
    {
        "225",
        "280",
        "350",
        "404.7",
        "439.7",
        "440",
        "445",
        "550.05",
        "602",
        "602.5",
        "610",
        "620",
        "650",
        "652",
        "695",
    }
)
