# Other people's work in Stat Check

Stat Check's own license is in the file named [LICENSE](LICENSE), in the same
folder as this page. This page covers what it uses. Checked on 2026-12-26 from each package's own license details.

## Food data

- **USDA FoodData Central** and USDA's nutrient retention factors: public
  domain (CC0 1.0). U.S. Department of Agriculture, Agricultural Research
  Service. FoodData Central. https://fdc.nal.usda.gov
- **Open Food Facts**, for barcodes USDA doesn't have: © Open Food Facts
  contributors, under the [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/),
  with contents under the [Database Contents License](https://opendatacommons.org/licenses/dbcl/1-0/).
  https://world.openfoodfacts.org. Products are looked up one at a time and
  kept on your own server. Publishing a database built from them means sharing
  it under the same license.

No food data is included in this repository or its images. Each server fetches
its own.

## Python packages

Installed unchanged from PyPI, each with its license text inside the image.
Nearly all are MIT, BSD, Apache 2.0, ISC or similar. The two others:

- **psycopg** (LGPL 3.0): used as a separate library, which a closed-source
  product may also do. It has to stay replaceable, and its license has to come
  with it.
- **certifi** (Mozilla Public License 2.0): only changes to its own files would
  have to be shared. There are none.

## Separate programs

`install/compose.yml` also runs the collector from
[garmin-grafana](https://github.com/arpanghosh8453/garmin-grafana) (BSD 3-Clause, Copyright (c)
2025, Arpan Ghosh), as its own published image and unchanged. None of it is copied here.

`install/open-wearables`, if you choose to start it, does the same with
[Open Wearables](https://github.com/the-momentum/open-wearables) (MIT).

## Services you connect yourself

Tandoor, Kroger, Logo.dev, Garmin, Open Wearables and Claude aren't part of Stat Check. Your
own account and their terms apply. Restaurant charts and logos belong to the
restaurants.
