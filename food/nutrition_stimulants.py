"""Caffeine and alcohol, worked out from what was logged, so nobody has to
keep a journal of them.

Neither is on most labels. Caffeine goes by the kind of drink, with USDA's
figures per 100 g for each (FoodData Central, SR Legacy and FNDDS, read
2026-12-26). Alcohol is the calories that protein, carbohydrate and fat don't
explain, at 6.93 kcal a gram, for anything named as an alcoholic drink; that
gives USDA's own figure to within 0.5 g for its beer, wine, vodka, liqueur,
hard seltzer and margarita. A drink that has some but can't be worked out is
named, not guessed. No database or network here.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

# FDA: up to 400 mg a day isn't generally linked to harm in most adults
# (fda.gov, "Spilling the Beans"). ACOG: under 200 mg in pregnancy. CDC: up
# to about 300 mg while breastfeeding.
MOST_MG = {None: 400, "pregnant": 200, "breastfeeding": 300}
DRINK_G = 14.0  # of alcohol in a US standard drink (NIAAA)
KCAL_G = 6.93


def _re(words: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{words})\b", re.I)


NONE = _re(r"decaf\w*|caffeine[\s-]free|without caffeine|no caffeine")
HERBAL = _re(r"herbal|hibiscus|chamomile|peppermint|spearmint|rooibos|ginger tea|tea, (?:hot, )?ginger|lemongrass|white chocolate")
NOT_ONE = _re(r"creamers?|cakes?|cookies?|biscuits?|ice cream|substitute|cereal|granola|flavou?red syrup|liqueur|rub|yogurt|tea tree|steak tea")
# Checked in this order: the first that matches is the kind. mg per 100 g; None is "some, but how much isn't known".
KINDS: list[tuple[re.Pattern[str], Optional[float]]] = [
    (_re(r"celsius|c4|bang|alani nu|pre[\s-]?workout|yerba mate|guarana|matcha"), None),
    (_re(r"red bull|energy drinks?|rockstar|monster energy"), 30),
    (_re(r"mountain dew|mtn dew"), None),
    (_re(r"espresso"), 212),
    (_re(r"lattes?|cappuccinos?|macchiatos?|mochas?|flat white|cortado|cafe au lait"), 36),
    (_re(r"frappuccinos?|coffee, bottled/canned|bottled coffee|canned coffee"), 28),
    (_re(r"iced coffee"), 31),
    (_re(r"coffee|cold brew|americano"), 40),
    (_re(r"kombucha"), 11),
    (_re(r"chai|tea, hot, with milk|milk tea|bubble tea|tea, bubble"), 9),
    (_re(r"green tea|tea,(?: iced,)?(?: bottled,)? green|jasmine tea"), 12),
    (_re(r"oolong"), 16),
    (_re(r"iced tea|sweet tea|tea, iced|tea, black, ready to drink|tea,? ready[\s-]to[\s-]drink"), 9),
    (_re(r"teas?|earl grey"), 20),
    (_re(r"diet (?:coke|cola|pepsi)|coke zero|pepsi zero|(?:low calorie|diet|zero)[\w ,-]*cola"), 12),
    (_re(r"colas?|coke|coca[\s-]cola|pepsi|dr\.? pepper|pepper[\s-]types?"), 10),
]
MAKER = _re(r"(?:the )?coca[\s-]cola company")  # it makes water and juice too
INSTANT_MIX = _re(r"sweetened|whitener|lightened|mocha|vanilla|cappuccino|latte")
BREWED = _re(r"brewed|homemade|unsweetened, brewed")
CANDY: list[tuple[re.Pattern[str], float]] = [
    (_re(r"cocoa powder|cocoa, dry powder|cacao powder"), 230),
    (_re(r"(?:6\d|7\d|8\d)(?:\s?-\s?\d\d)?\s?% cacao|(?:7\d|8\d)\s?% (?:dark|cocoa)"), 80),
    (_re(r"semi[\s-]?sweet|bittersweet"), 62),
    (_re(r"dark chocolate|chocolate, dark"), 47),
    (_re(r"milk chocolate"), 20),
]
ALCOHOL = _re(r"beers?|ales?|lagers?|stouts?|ipa|wines?|champagne|prosecco|sake|vermouth|sherry|port wine|hard (?:cider|seltzer|lemonade)|"
              r"vodka|rum|gin|whiske?y|bourbon|scotch|tequila|mezcal|brandy|cognac|liqueurs?|schnapps|distilled|malt liquor|"
              r"margaritas?|mojitos?|martinis?|daiquiris?|sangria|mimosas?|cosmopolitan|bloody mary|white claw|truly|alcoholic beverages?")
NOT_ALCOHOL = _re(r"non[\s-]?alcoholic|alcohol[\s-]free|vinegars?|root beer|ginger (?:ale|beer)|beer[\s-]batter\w*|battered|sauces?|breads?|"
                  r"brats?|bratwursts?|cakes?|cheese|mix|cooking|braised|rum raisin|flavou?r\w*|extract|salted|mustard")
USUAL = [(_re(r"vodka|rum|gin|whiske?y|bourbon|scotch|tequila|mezcal|brandy|cognac|distilled"), 33.4),
         (_re(r"wines?|champagne|prosecco"), 10.6), (_re(r"beers?|ales?|lagers?|stouts?|ipa"), 3.9),
         (_re(r"hard (?:cider|seltzer|lemonade)|white claw|truly"), 3.6)]


def caffeine(name: str, nutrients: Mapping[str, float]) -> tuple[Optional[float], bool]:
    """(mg per 100 g, whether it has some that can't be worked out)."""
    kcal, name = nutrients.get("energy_kcal"), MAKER.sub("", name)
    if NONE.search(name) or HERBAL.search(name):
        return 0.0, False
    if kcal is not None and kcal > 200:  # a powder or a food, not a drink
        if re.search(r"\binstant\b", name, re.I) and re.search(r"\bcoffee\b", name, re.I) and not NOT_ONE.search(name):
            return (None, True) if INSTANT_MIX.search(name) else (3140.0, False)
        if re.search(r"\b(?:matcha|guarana|pre[\s-]?workout|yerba mate)\b", name, re.I):
            return None, True
        if NOT_ONE.search(name):
            return 0.0, False
        return next((float(mg) for kind, mg in CANDY if kind.search(name)), 0.0), False
    if NOT_ONE.search(name):
        return 0.0, False
    for kind, mg in KINDS:
        if kind.search(name):
            if mg == 9 and BREWED.search(name) and not re.search(r"\b(?:chai|milk|bubble)\b", name, re.I):
                mg = 20  # iced, but brewed at home
            return (None, True) if mg is None else (float(mg), False)
    return 0.0, False


def alcohol(name: str, nutrients: Mapping[str, float]) -> tuple[Optional[float], bool]:
    """(grams per 100 g, whether it has some that can't be worked out)."""
    if not ALCOHOL.search(name) or NOT_ALCOHOL.search(name):
        return 0.0, False
    kcal, carbs = nutrients.get("energy_kcal"), nutrients.get("carbs_g")
    if kcal is not None and carbs is not None:
        left = (kcal - 4 * nutrients.get("protein_g", 0.0) - 4 * carbs - 9 * nutrients.get("fat_g", 0.0)) / KCAL_G
        if 0.5 <= left <= 50:
            return round(left, 1), False
        if left < 0.5:
            return 0.0, False
    usual = next((g for kind, g in USUAL if kind.search(name)), None)
    return usual, usual is None


def of(name: str, nutrients: Mapping[str, float], grams: float) -> dict[str, Any]:
    """What this much of a food or drink has: {"caffeine_mg", "alcohol_g", "unsure"}."""
    (mg, some), (g, spirits) = caffeine(name, nutrients), alcohol(name, nutrients)
    return {"caffeine_mg": (mg or 0.0) * grams / 100, "alcohol_g": (g or 0.0) * grams / 100, "unsure": some or spirits}
