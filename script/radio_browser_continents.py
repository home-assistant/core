"""Helper script to update the Radio Browser continent mapping.

The mapping is generated from the territory containment data of the Unicode CLDR.
To update to a newer CLDR release, change CLDR_VERSION and run this script.
"""

from collections.abc import Iterator
import json
from pathlib import Path
from urllib.request import urlopen

from hassfest.serializer import format_python_namespace

CLDR_VERSION = "49.1.0"
CLDR_URL = (
    "https://raw.githubusercontent.com/unicode-org/cldr-json/"
    f"{CLDR_VERSION}/cldr-json/cldr-core/supplemental/territoryContainment.json"
)

# UN M49 region code per continent. North America (003) includes
# Central America and the Caribbean.
REGIONS = {
    "africa": "002",
    "asia": "142",
    "europe": "150",
    "north_america": "003",
    "oceania": "009",
    "south_america": "005",
}

# Intentional deviations from the CLDR, which lists these in Asia.
OVERRIDES = {"CY": "europe", "TR": "europe"}

# Outlying Oceania is not expanded, as it holds Antarctica (AQ) and remote
# islands outside Oceania. The integration lists unmapped codes under "Other".
SKIPPED_GROUPS = {"QO"}


def _territories(containment: dict, region: str) -> Iterator[str]:
    """Return all territory codes within a region."""
    for code in containment[region]["_contains"]:
        if code.isdigit():
            yield from _territories(containment, code)
        elif code not in SKIPPED_GROUPS:
            yield code


def _build_mapping(containment: dict) -> dict[str, str]:
    """Build the continent mapping and reject duplicate territory assignments."""
    mapping: dict[str, str] = {}

    for continent, region in REGIONS.items():
        for code in _territories(containment, region):
            if code in mapping:
                raise ValueError(f"Duplicate territory assignment: {code}")
            mapping[code] = continent

    mapping.update(OVERRIDES)
    return mapping


def _generate() -> None:
    """Fetch CLDR data and generate the continent mapping module."""
    with urlopen(CLDR_URL) as response:
        territory_containment = json.load(response)["supplemental"][
            "territoryContainment"
        ]

    mapping = _build_mapping(territory_containment)

    generator_string = f"""script.radio_browser_continents

Generated from the territory containment data of the Unicode CLDR {CLDR_VERSION},
used under the Unicode License V3: https://www.unicode.org/license.txt
"""

    Path("homeassistant/components/radio_browser/continents.py").write_text(
        format_python_namespace(
            {"CONTINENT_BY_COUNTRY": mapping},
            generator=generator_string,
            annotations={"CONTINENT_BY_COUNTRY": "Final[dict[str, str]]"},
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    _generate()
