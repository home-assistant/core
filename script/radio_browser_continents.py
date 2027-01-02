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

Generated from the territory containment data of the Unicode CLDR {CLDR_VERSION}.

UNICODE LICENSE V3

COPYRIGHT AND PERMISSION NOTICE

Copyright © 2015-2024 Unicode, Inc.

NOTICE TO USER: Carefully read the following legal agreement. BY
DOWNLOADING, INSTALLING, COPYING OR OTHERWISE USING DATA FILES, AND/OR
SOFTWARE, YOU UNEQUIVOCALLY ACCEPT, AND AGREE TO BE BOUND BY, ALL OF THE
TERMS AND CONDITIONS OF THIS AGREEMENT. IF YOU DO NOT AGREE, DO NOT
DOWNLOAD, INSTALL, COPY, DISTRIBUTE OR USE THE DATA FILES OR SOFTWARE.

Permission is hereby granted, free of charge, to any person obtaining a
copy of data files and any associated documentation (the "Data Files") or
software and any associated documentation (the "Software") to deal in the
Data Files or Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, and/or sell
copies of the Data Files or Software, and to permit persons to whom the
Data Files or Software are furnished to do so, provided that either (a) this
copyright and permission notice appear with all copies of the Data
Files or Software, or (b) this copyright and permission notice appear in
associated Documentation.

THE DATA FILES AND SOFTWARE ARE PROVIDED "AS IS", WITHOUT WARRANTY OF ANY
KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT OF
THIRD PARTY RIGHTS.

IN NO EVENT SHALL THE COPYRIGHT HOLDER OR HOLDERS INCLUDED IN THIS NOTICE
BE LIABLE FOR ANY CLAIM, OR ANY SPECIAL INDIRECT OR CONSEQUENTIAL DAMAGES,
OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS,
WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION,
ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THE
DATA FILES OR SOFTWARE.

Except as contained in this notice, the name of a copyright holder shall
not be used in advertising or otherwise to promote the sale, use or other
dealings in these Data Files or Software without prior written
authorization of the copyright holder.

SPDX-License-Identifier: Unicode-3.0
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
