"""Offline sample of real attributed Polish climbing gyms from OpenStreetMap (ADR-0027, #1024).

Public directory data only; zero user data. Eiger's coordinates are exact from
`docs/research/osm-polish-climbing-gyms.md`; the remaining entries carry approximate city WGS84
coordinates alongside their verified OSM element IDs and cities for offline local seeding.
"""

from ai_trainer.domain.venue_directory import OSM_SOURCE, DirectoryVenueEntry

SAMPLE_VENUES: tuple[DirectoryVenueEntry, ...] = (
    DirectoryVenueEntry(
        osm_type="node",
        osm_id=1365362489,
        name="Eiger",
        city="Wrocław",
        country="PL",
        latitude=51.1104422,
        longitude=16.9922444,
        climbing_boulder=None,
        climbing_sport=None,
        source=OSM_SOURCE,
        source_url="https://www.openstreetmap.org/node/1365362489",
    ),
    DirectoryVenueEntry(
        osm_type="node",
        osm_id=4216846912,
        name="Murall Annopol",
        city="Warszawa",
        country="PL",
        latitude=52.3037,
        longitude=21.0226,
        climbing_boulder=None,
        climbing_sport=None,
        source=OSM_SOURCE,
        source_url="https://www.openstreetmap.org/node/4216846912",
    ),
    DirectoryVenueEntry(
        osm_type="node",
        osm_id=3992530690,
        name="AVATAR Centrala Ruchu",
        city="Kraków",
        country="PL",
        latitude=50.0725,
        longitude=19.9912,
        climbing_boulder=None,
        climbing_sport=None,
        source=OSM_SOURCE,
        source_url="https://www.openstreetmap.org/node/3992530690",
    ),
    DirectoryVenueEntry(
        osm_type="node",
        osm_id=4222629925,
        name="Crux Boulder",
        city="Warszawa",
        country="PL",
        latitude=52.2266,
        longitude=21.0155,
        climbing_boulder=True,
        climbing_sport=None,
        source=OSM_SOURCE,
        source_url="https://www.openstreetmap.org/node/4222629925",
    ),
    DirectoryVenueEntry(
        osm_type="node",
        osm_id=4335081311,
        name="Elewator",
        city="Gdańsk",
        country="PL",
        latitude=54.3587,
        longitude=18.6365,
        climbing_boulder=None,
        climbing_sport=None,
        source=OSM_SOURCE,
        source_url="https://www.openstreetmap.org/node/4335081311",
    ),
    DirectoryVenueEntry(
        osm_type="node",
        osm_id=1084218707,
        name="Climbing Spot",
        city="Poznań",
        country="PL",
        latitude=52.4216,
        longitude=16.9245,
        climbing_boulder=None,
        climbing_sport=None,
        source=OSM_SOURCE,
        source_url="https://www.openstreetmap.org/node/1084218707",
    ),
)
