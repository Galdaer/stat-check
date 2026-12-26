"""Added sugar per 100 g, for foods whose data only lists total sugars.

Limits on sugar are for ADDED sugar: the sugar in fruit, vegetables and plain
milk doesn't count. USDA's generic foods list only the total, so the added
part is worked out here from what the food is. None means it can't be told
(a sauce, bread or mix made with some sugar), which lowers the nutrient's
coverage instead of counting as zero.
"""

from __future__ import annotations

import re
from typing import Optional

KEY = "added_sugars_g"

SWEETENER = re.compile(r"^(sugars?|honey|syrups?|molasses|sweeteners?)$")
# A drink sweetened with sugar has no other source of it.
SOFT_DRINK = re.compile(r"\b(carbonated|iced tea|sweet tea|lemonade|soda|cola)\b")
NONE_ADDED = re.compile(r"\b(unsweetened|no sugar added|without added sugar|no added sugar)\b")
SWEETENED = re.compile(r"\b(sugar|sweetened|honey|candied|glazed|chocolate|flavou?red|fruit|syrup|"
                       r"dressing|sauce|breaded|barbecue|teriyaki|dry mix)\b")
# Whole or single-ingredient foods, by the first part of USDA's name.
PLAIN = re.compile(
    r"^(alcoholic beverage|apples?|apricots?|asparagus|avocados?|bananas?|beans|beef|beets?|bison|"
    r"black beans|blackberries|blueberries|broccoli|brussels sprouts|butter|buttermilk|cabbage|"
    r"carrots|cauliflower|celery|cheese|cherries|chicken|chickpeas.*|coriander.*|corn|cornmeal|"
    r"cornstarch|cream|crustaceans|cucumber|egg|eggs|eggplant|fish|flour|garlic|ginger root|grapes|"
    r"kale|lamb|leavening agents|leeks|lemon juice|lentils|lettuce|lime juice|melons|milk|mushrooms?|"
    r"nuts|oats|oil|okra|onions?|oranges?|parsley|peaches|peanuts|pears?|peas.*|peppers|pineapple|"
    r"plums?|pork|potatoes?|quinoa|raspberries|rice|salt|seeds|spelt|spices|spinach|squash|"
    r"strawberries|sweet potatoe?s?|tapioca|tomato products|tomatoe?s?|turkey|turnips|vinegar|"
    r"watermelon|wheat flour|yogurt)$")


def added_sugar(description: str, nutrients: dict[str, float]) -> Optional[float]:
    if KEY in nutrients:
        return nutrients[KEY]
    total = nutrients.get("sugars_g")
    name = description.lower().strip()
    first = name.split(",")[0].strip()
    if SWEETENER.match(first):
        return total
    if NONE_ADDED.search(name):
        return 0.0
    if SOFT_DRINK.search(name):
        return total if total is not None else nutrients.get("carbs_g")
    if not SWEETENED.search(name) and (PLAIN.match(first) or re.search(r"\b(raw|fresh)\b", name)
                                       or "wine" in name):
        return 0.0
    # So little sugar in all that counting it as added can't mislead.
    if total is not None and total <= 1:
        return total
    return None


def with_added_sugar(foods: dict[int, dict]) -> dict[int, dict]:
    """The same foods, each with its added sugar where it can be told."""
    out = {}
    for fid, food in foods.items():
        added = added_sugar(food["description"], food["nutrients"])
        out[fid] = food if added is None else {**food, "nutrients": {**food["nutrients"], KEY: added}}
    return out
