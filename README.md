# Offline Transit

Offline public transport maps and route search for cities you travel to. This repository holds the built app, its city packs and the code that rebuilds the packs every night (`pipeline/`, `cities/`).

## Request a city

Look for the city in the app and tap "Request". It opens a new issue here with the right text. The check runs by itself and answers in the issue. The issue is public, so add nothing personal. A city is published if a current open timetable exists and its licence allows it.

## Data sources
- [IETT GTFS (bus and Metrobus)](https://data.ibb.gov.tr/dataset/iett-gtfs-verisi): Istanbul Metropolitan Municipality, IETT. Adapted: names cleaned, times between terminals estimated. Licence: [CC BY 4.0, IMM Open Data License](https://data.ibb.gov.tr/license)
- [Rail and ferry lines, map](https://github.com/rahimov0/vapur-istanbul): © OpenStreetMap contributors Licence: [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)
- [Detailed street map](https://protomaps.com): © OpenStreetMap contributors. Tiles: Protomaps. Adapted: cut to the city, buildings and shops left out. Licence: [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)
- [Restaurants, sights and shops](https://overturemaps.org): Overture Maps Foundation. Includes data from Meta, Foursquare, Microsoft and AllThePlaces. Adapted: selected, names shortened. Opening hours, sights, squares, parks and districts: © OpenStreetMap contributors, ODbL 1.0. Licence: [CDLA Permissive 2.0, Apache 2.0, CC0 1.0, ODbL 1.0](https://docs.overturemaps.org/attribution/)

The data was converted and simplified. Times between timepoints are estimates. No warranty, and not an official service of any transport operator.
