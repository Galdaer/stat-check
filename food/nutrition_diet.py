"""Does an ingredient fit what the person avoids, going by its name?

What they avoid is the "diet" setting: {rule: "strict" or "prefer"}, empty for
a new user. RULES holds every rule. "strict" only ever clears what it knows:
  "no"       has it (or usually does: soy sauce has wheat)
  "check"    depends on the product, so the label decides (broth, tamari)
  "ok"       a plain food without it
  "unknown"  not recognized, which callers must treat as "no"
"prefer" never leaves anything out; it only says so.
A recipe's own "gluten-free" tag is never used: a tagged recipe can still
list rustic bread. This reads names, not packages; it can't rule out
cross-contact, so nothing built on it may say "safe". Halal and kosher rest on
certification, which a name can't show, so they aren't rules here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

from nutrition_lists import LISTS
from said import Wrong


def _any(words: str) -> re.Pattern:
    parts = [w.strip().replace(" ", r"[\s-]+") for w in words.split(",")]
    return re.compile(r"\b(?:" + "|".join(parts) + r")(?:e?s)?\b")


# Names that hold a forbidden word but are fine. Taken out before looking.
FINE = _any("coconut milk, almond milk, soy milk, rice milk, cashew milk, oat milk, dairy free milk, non dairy milk, "
            "coconut cream, coconut yogurt, peanut butter, almond butter, cashew butter, sunflower butter, "
            "butter lettuce, butter bean, cream of tartar, baking soda, rice flour, almond flour, coconut flour, "
            "chickpea flour, tapioca flour, potato flour, corn flour, buckwheat, rice noodle, rice paper, "
            "vegan butter, vegan cheese, dairy free cheese, dairy free butter, dairy free yogurt, "
            "everything but the bagel, everything bagel seasoning, everything bagel spice, bagel seasoning")
# The fine names that are still a packaged product.
FINE_PACKAGED = _any("vegan butter, vegan cheese, dairy free cheese, dairy free butter, dairy free yogurt, "
                     "coconut yogurt, rice noodle, rice milk, oat milk, buckwheat, chickpea flour, corn flour, "
                     "everything but the bagel, everything bagel seasoning, everything bagel spice, bagel seasoning")
GLUTEN = _any("flour, wheat, bread, breadcrumb, panko, crust, crouton, naan, pita, bagel, biscuit, cracker, "
              "pasta, spaghetti, macaroni, noodle, orzo, ramen, udon, couscous, bulgur, farro, spelt, semolina, "
              "seitan, barley, rye, malt, beer, soy sauce, shoyu, teriyaki, hoisin, oyster sauce, "
              "sweet and sour sauce, shaoxing, shaoxing wine, chinese cooking wine, cornbread, muffin mix, "
              "corn muffin mix, pancake mix, cake mix, puff pastry, pastry, dumpling, wonton, flour tortilla, "
              "brewer's yeast, brewers yeast")
DAIRY = _any("milk, buttermilk, butter, ghee, cream, half and half, cheese, cheddar, parmesan, parmigiano, "
             "mozzarella, feta, gouda, gruyere, ricotta, pecorino, halloumi, paneer, brie, stilton, queso, "
             "yogurt, yoghurt, kefir, whey, casein, custard, ice cream, ranch")
LABEL = _any("broth, stock, bouillon, tamari, coconut amino, amino, worcestershire, worcestershire sauce, sriracha, "
             "hot sauce, chili sauce, chile sauce, sambal, sambal oelek, belacan, fish sauce, miso, mustard, "
             "dijon, mayo, mayonnaise, ketchup, bbq sauce, barbecue sauce, salsa, hummus, tahini, pesto, dressing, "
             "curry powder, chili powder, chilli powder, garam masala, seasoning, spice mix, rub, tortilla, "
             "tortilla chip, oat, granola, bacon, ham, sausage, chorizo, pepperoni, deli, rotisserie, jerky, "
             "curry paste, horseradish, margarine, whipped topping, hot cocoa, hazelnut spread, hash brown, fries, baking powder, passata, pasta sauce, marinara, soda, "
             "dr. pepper, sauce, soup, chocolate, cocoa mix, protein powder, veggie burger, tofu, tempeh")
PLAIN = _any("water, salt, pepper, peppercorn, sugar, honey, maple syrup, agave, stevia, coconut sugar, oil, lard, "
             "pork fat, shortening, vinegar, lemon, lime, orange, juice, wine, sherry, mirin, baking soda, cornstarch, "
             "starch, vanilla, msg, yeast, sesame, egg, yolk, egg white, beef, steak, pork, lamb, veal, chicken, turkey, "
             "thigh, breast, roast, salmon, tuna, cod, tilapia, shrimp, fish, scallop, rice, quinoa, millet, cornmeal, "
             "polenta, corn, bean, chickpea, lentil, pea, edamame, potato, potatoe, sweet potato, yam, onion, shallot, "
             "scallion, leek, chive, garlic, clove, ginger, carrot, celery, rib, broccoli, broccolini, cauliflower, "
             "cabbage, coleslaw mix, kale, spinach, lettuce, chard, arugula, asparagus, zucchini, zucchinis, squash, eggplant, "
             "cucumber, pumpkin, beet, radish, mushroom, tomato, tomatoe, tomato paste, chili, chilli, chile, chilies, "
             "jalapeno, serrano, okra, avocado, vegetable, apple, banana, berry, berries, blueberry, strawberry, "
             "strawberries, grape, pear, peach, mango, pineapple, raisin, date, almond, cashew, walnut, pecan, "
             "pistachio, peanut, nut, seed, coconut, parsley, cilantro, coriander, basil, oregano, thyme, rosemary, "
             "sage, dill, mint, bay leaf, leaf, tarragon, cumin, turmeric, tumeric, paprika, cayenne, cinnamon, "
             "nutmeg, star anise, allspice, cardamom, herb, spice, red pepper flake, curry leaf, "
             "bay leaves, curry leaves, gochugaru, flaxseed, flax meal, chia, golden syrup, molasses, arrowroot, cherry, cherries, "
             "cranberry, cranberries, raspberry, raspberries, blackberry, blackberries, apricot, plum, kiwi, melon, watermelon, "
             "grapefruit, papaya, pomegranate, hazelnut, macadamia, fennel, parsnip, turnip, rutabaga, artichoke, bok choy, "
             "caper, jicama, radicchio, lemongrass, saffron, cocoa powder, cacao powder, cacao nib, unsweetened cocoa, dutch processed cocoa, dutch process cocoa")
# Baked, breaded and boxed foods. The plain food in the name says nothing about the rest: apple pie, fish sticks.
MADE = _any("pie, tart, cobbler, crumble, cake, cupcake, cheesecake, muffin, cookie, brownie, waffle, pancake, crepe, scone, "
            "donut, doughnut, danish, croissant, strudel, turnover, pretzel, pudding, cereal, corn flake, puff, bar, nugget, "
            "fish stick, corn dog, egg roll, spring roll, potsticker, gyoza, pierogi, gnocchi, ravioli, lasagna, pizza, burrito, "
            "stuffing, breaded, battered, crispy, tempura, fritter, chimichanga, taquito, enchilada, quesadilla, tamale, taco, sushi, "
            "roll, bun, sandwich, sub, wrap, slider, meatball, meatloaf, patty, patties, meal, entree, dinner, bowl, kit, skillet, casserole, "
            "gravy, creamer, icing, frosting, dip, spread, shake, smoothie, dessert, candy, candies, gum, gummies, truffle, caramel, toffee, "
            "snack, crisp, chip, bite, cluster, oatmeal, formula, food, treat, topper, potato salad, pasta salad, chicken salad, tuna salad, "
            "egg salad, mashed, scalloped, au gratin, creamy, cheesy, loaded, stuffed, glazed, flavored, flavor, mix, blend, medley, "
            "drink, latte, beverage, energy, licorice, twist, cone, wafer, toast, breadstick, onion ring, chicken strip, creamed, crunchy, parfait, sorbet, alfredo, scampi, tzatziki, "
            "parmigiana, garlic knot, mochi, buffalo style, stir in, hash, risotto, pilaf, curry, paste, batter, coated, prepared")
NOT_MADE = re.compile(r"\b(?:(?:pumpkin |apple )?pie (?:spice|pumpkin|apple)s?|(?:muffin|pie|cake|cookie) (?:tin|pan|plate|dish|sheet|liner)s?|"
                      r"crumbles|(?:creamy|crunchy) (?:natural |unsalted |salted )?(?:peanut|almond|cashew|sunflower) butter|truffle oil|stuffed olives?|tart cherr(?:y|ies)|"
                      r"(?:almond|cashew|hazelnut|pistachio|walnut|peanut) paste|pancake syrup|rice cakes?|bar of|for [^,;(]*|(?:tomato|garlic|ginger|onion|chile|chili|sesame|date|vanilla bean|lemongrass) paste|"
                      r"(?:coleslaw|spring|trail|nut) mix|curry lea(?:f|ves)|crispy (?:fried )?(?:onion|shallot|garlic)s|stir fry|bite[\s-]+sized?|"
                      r"chocolate chips?|coconut chips?|hash browns?|mashed (?:\w+ )?(?:banana|avocado|sweet potato|potato)e?s?|"
                      r"(?:into|in) [^,;(]*)\b")
MARKED_GF = re.compile(r"\bgf\b|gluten[\s-]*free")
MARKED_DF = re.compile(r"\bdf\b|(?:dairy|lactose)[\s-]*free|\bvegan\b")
# "dairy-free plant butter", "vegan cheddar shreds": the claim covers the food it describes,
# and nothing past a comma, "and", "or" or "with". Lactose-free isn't one: that's still milk.
# A plant butter or milk isn't dairy, though the label still decides.
SAID_DF = re.compile(r"(?<!not )(?<!egg )\b(?:(?:dairy|milk)[\s-]*free|non[\s-]*dairy|vegan|plant(?:[\s-]*based)?)\b[\s-]+"
                     r"(?:(?!and\b|or\b|with\b|plus\b|in\b|for\b|lactose\b)[a-z']+[\s-]+){0,3}?" + DAIRY.pattern + r"(?:[\s-]+" + DAIRY.pattern + ")*")
SWAPPED_OUT = re.compile(r"\b(?:replaces|instead of|in place of|swap(?:ped)? for|for (?=chinese|shaoxing))[^;,)]*")

# Where something goes, not what it is: "salt in crust", "2 eggs for the crust". "Salmon in crust" is a dish.
_PUT = r"(?:salt|sugar|eggs?|yolks?|egg whites?|water|oil|vinegar|vanilla|cinnamon|yeast|baking soda|cornstarch)"
PLACED = re.compile(rf"(?<=\b)({_PUT}) (?:in|into) (?:the )?(?:(?:pie|pizza|tart) )?crusts?\b|\bfor (?:the )?(?:(?:pie|pizza|tart) )?crusts?\b")


# "sambal (check label for wheat)" asks a question; it doesn't say it has wheat.
ASKS = re.compile(r"\bcheck (?:the )?labels?\b[^;,)]*")


# USDA's name for tamari, which has no wheat in it. The label still decides.
USDA_TAMARI = re.compile(r"\bsoy sauce made from soy \(tamari\)")


def _clean(text: str) -> str:
    text = (text or "").casefold().replace("ñ", "n").replace("è", "e").replace("’", "'")
    return USDA_TAMARI.sub("tamari", re.sub(r"[*_]", " ", text))


# Made of several things, so for any allergen the label decides.
MIXED = _any("bread, breadcrumb, panko, crust, crouton, naan, pita, bagel, biscuit, cracker, pasta, macaroni, noodle, "
             "ramen, cornbread, muffin mix, corn muffin mix, pancake mix, cake mix, puff pastry, pastry, dumpling, "
             "wonton, flour tortilla, soy sauce, teriyaki, hoisin, oyster sauce, sweet and sour sauce, "
             "ice cream, custard, ranch, queso")
NOTHING = re.compile(r"(?!)")
_NAMED = "(?:" + "|".join(p.pattern for p in (GLUTEN, DAIRY, LABEL, MIXED, FINE_PACKAGED)) + ")"


def _claim(says: str, foods: str = _NAMED) -> re.Pattern:
    """A claim and the food it describes: "gluten-free soy sauce", "tamari (GF)". Nothing past a comma, "and",
    "or" or "with", and not "gluten-free if needed"."""
    food = rf"{foods}(?:[\s-]+{foods})*"
    return re.compile(rf"(?<!not )(?<!non )(?<!non-)\b(?:{says})\b[\s-]+(?:(?!and\b|or\b|with\b|plus\b|in\b|for\b|if\b|lactose\b)[a-z']+[\s-]+){{0,3}}?{food}"
                      rf"|{food}\s*[,(]?\s*(?:{says})(?=\s*(?:[),;]|$))")


_GF, _DF = r"(?:certified[\s-]+)?(?:gluten[\s-]*free|gf)", r"(?:dairy|milk)[\s-]*free|df"
# What settles a rule by the name alone. "Vegan" and "non-dairy" don't: a non-dairy creamer can hold casein.
CLAIMS = {"gluten": _claim(_GF), "dairy": _claim(_DF)}
# On the label list for their gluten only, so a gluten-free one has nothing left to ask about dairy.
GF_NO_DAIRY = _claim(_GF, _any("oat, tamari, soy sauce, coconut amino, amino, rice noodle").pattern)

EGG = _any("egg, yolk, mayo, mayonnaise, aioli, meringue, hollandaise, bearnaise, custard, frittata, omelet, omelette, "
           "quiche, eggnog, albumen, albumin, egg roll")
FISH = _any("fish, salmon, tuna, cod, tilapia, halibut, trout, sardine, anchovy, anchovies, mackerel, haddock, snapper, "
            "catfish, mahi, pollock, flounder, sole, bass, sea bass, grouper, swordfish, monkfish, perch, herring, eel, "
            "caviar, roe, surimi, bonito, dashi, worcestershire, caesar, fish sauce, lox")
SHELLFISH = _any("shellfish, shrimp, prawn, crab, lobster, crawfish, crayfish, langoustine, krill, scallop, clam, mussel, "
                 "oyster, squid, calamari, octopus, abalone, escargot, belacan, shrimp paste, surimi")
TREE_NUTS = _any("nut, almond, walnut, pecan, cashew, pistachio, hazelnut, filbert, macadamia, brazil nut, pine nut, "
                 "pignoli, chestnut, marzipan, praline, nutella, nougat, frangipane, amaretto, amaretti, gianduja, "
                 "pesto, trail mix")
PEANUT = _any("peanut, groundnut, satay, trail mix, mixed nut")
SOY = _any("soy, soya, soybean, soy sauce, shoyu, tamari, tofu, tempeh, edamame, miso, natto, teriyaki, hoisin, tvp, "
           "textured vegetable protein, yuba")
SESAME = _any("sesame, tahini, hummus, houmous, halva, halvah, zaatar, za'atar, gomasio, furikake, benne, "
              "everything bagel, everything seasoning")
WHEAT = _any("flour, wheat, bread, breadcrumb, panko, crust, crouton, naan, pita, bagel, biscuit, cracker, pasta, "
             "spaghetti, macaroni, noodle, orzo, ramen, udon, couscous, bulgur, farro, spelt, semolina, seitan, "
             "soy sauce, shoyu, teriyaki, hoisin, cornbread, muffin mix, corn muffin mix, pancake mix, cake mix, "
             "puff pastry, pastry, dumpling, wonton, flour tortilla")
PORK = _any("pork, bacon, ham, sausage, prosciutto, pancetta, pepperoni, salami, chorizo, carnitas, bratwurst, spam, "
            "lardon, lard, gammon, guanciale, mortadella, andouille, kielbasa, hot dog, hotdog, frankfurter, pulled pork")
MEAT = _any("meat, beef, steak, pork, lamb, mutton, veal, goat, bison, venison, elk, rabbit, chicken, turkey, duck, goose, "
            "quail, hen, poultry, thigh, breast, drumstick, wing, roast, rib, brisket, sirloin, ribeye, chuck, tenderloin, "
            "liver, giblet, meatball, meatloaf, hamburger, burger, pastrami, jerky, rotisserie, deli, gelatin, gelatine, "
            "tallow, suet, duck fat, chicken fat, schmaltz, bone broth, bacon, ham, sausage, prosciutto, pancetta, "
            "pepperoni, salami, chorizo, carnitas, bratwurst, spam, lardon, lard, gammon, guanciale, mortadella, "
            "andouille, kielbasa, hot dog, hotdog, frankfurter")
HONEY = _any("honey, bee pollen, royal jelly")
ALCOHOL = _any("alcohol, wine, beer, ale, lager, stout, sherry, mirin, sake, brandy, cognac, rum, vodka, gin, whiskey, "
               "whisky, bourbon, tequila, liqueur, vermouth, marsala, madeira, champagne, prosecco, shaoxing, hard cider, "
               "kahlua, amaretto, grand marnier")
_OTHER_ANIMAL = r"\b(?:turkey|chicken|beef|duck|lamb|salmon|vegan|vegetarian|veggie|plant[\s-]*based|tofu|tempeh|mushroom|coconut|soy)\s+"
NOT_MEAT = re.compile(r"\b(?:ribs? (?:of )?celery|celery ribs?|beefsteak tomato(?:e?s)?|goat(?:'?s)? (?:cheese|milk)|(?:dark|medium|light) roast|"
                      r"chicken of the woods|lamb'?s? lettuce|duck sauce|hen of the woods)\b")
NOT_PORK = re.compile(_OTHER_ANIMAL + r"(?:\w+\s+)?(?:bacon|ham|sausage|pepperoni|salami|chorizo|hot ?dog|kielbasa|bratwurst|andouille)s?\b")
NOT_DRINK = re.compile(r"\bsugar alcohols?\b|\b(?:(?:red|white|rice)\s+)?(?:wine|sherry|champagne|beer|malt)\s+vinegars?\b|\b(?:root|ginger)\s+(?:beer|ale)s?\b")
NOT_SHELL = re.compile(r"\boyster (?:mushroom|cracker)s?\b")
NOT_NUT = re.compile(r"\bwater chestnuts?\b")
BROTHS = _any("broth, stock, bouillon, soup, gravy, refried bean, marshmallow, gummy, gummies, kimchi")
VEG_BROTH = re.compile(r"\b(?:vegetable|veggie|mushroom|vegan|vegetarian)\s+(?:broth|stock|bouillon|soup)s?\b")
_VEGAN = r"\bvegan\b|\bplant[\s-]*based\b"
_VEGGIE = _VEGAN + r"|\b(?:vegetarian|veggie|meatless)\b|\bmeat[\s-]*free\b"


def _free(words: str) -> re.Pattern:
    return re.compile(rf"\b(?:{words})[\s-]*free\b|\bno (?:{words})s?\b")


@dataclass(frozen=True)
class Test:
    """One kind of food. fine: names that hold one of its words but aren't it.
    marked: the maker says it's without, which leaves it to the label."""
    has: re.Pattern
    fine: re.Pattern = NOTHING
    marked: re.Pattern = NOTHING

    def find(self, text: str) -> Optional[str]:
        got = self.has.search(self.fine.sub(" ", text))
        return got[0] if got else None


@dataclass(frozen=True)
class Rule:
    """name: on the settings page. noun: in "Usually has ...". maybe: what the
    label decides, besides any mixed product for an allergen."""
    name: str
    noun: str
    tests: tuple[Test, ...]
    allergen: bool = True
    maybe: re.Pattern = NOTHING
    maybe_fine: re.Pattern = NOTHING
    # What packages and Kroger call it, and Open Food Facts' tags.
    listed: re.Pattern = NOTHING
    tags: tuple[str, ...] = ()
    part_of: str = ""  # the long list this food is on (nutrition_lists)


# A maker's "dairy-free" doesn't clear milk: lactose-free milk is still milk.
_GLUTEN, _DAIRY = Test(GLUTEN, FINE, MARKED_GF), Test(DAIRY, FINE)
_EGG = Test(EGG, marked=re.compile(_free("egg").pattern + "|" + _VEGAN))
_FISH, _SHELL = Test(FISH, marked=re.compile(_VEGGIE)), Test(SHELLFISH, NOT_SHELL, re.compile(_VEGGIE))
_MEAT = Test(MEAT, NOT_MEAT, re.compile(_VEGGIE))

RULES: dict[str, Rule] = {
    "gluten": Rule("Gluten-free", "gluten", (_GLUTEN,), tags=("en:gluten",),
                   listed=re.compile(r"wheat|cereal|gluten|barley|rye\b|spelt|triticale", re.I)),
    "dairy": Rule("Dairy-free", "dairy", (_DAIRY,), tags=("en:milk",), listed=re.compile(r"milk|lactose|dairy", re.I)),
    "egg": Rule("No eggs", "egg", (_EGG,), tags=("en:eggs",), listed=re.compile(r"\begg", re.I)),
    "fish": Rule("No fish", "fish", (_FISH,), tags=("en:fish",), listed=re.compile(r"\bfish", re.I)),
    "shellfish": Rule("No shellfish", "shellfish", (_SHELL,), tags=("en:crustaceans", "en:molluscs"),
                      listed=re.compile(r"shellfish|crustacea|mollus", re.I)),
    "tree_nuts": Rule("No tree nuts", "tree nuts", (Test(TREE_NUTS, NOT_NUT, _free("nut|tree nut")),), tags=("en:nuts",),
                      listed=re.compile(r"\bnuts?\b|tree|almond|cashew|walnut|pecan|pistachio|hazelnut|macadamia", re.I)),
    "peanut": Rule("No peanuts", "peanut", (Test(PEANUT, marked=_free("nut|peanut")),), tags=("en:peanuts",),
                   listed=re.compile(r"peanut|^nuts?\b", re.I)),
    "wheat": Rule("No wheat", "wheat", (Test(WHEAT, FINE, re.compile(MARKED_GF.pattern + "|" + _free("wheat").pattern)),),
                  tags=("en:gluten",), listed=re.compile(r"wheat|cereal|gluten|spelt|triticale", re.I)),
    "soy": Rule("No soy", "soy", (Test(SOY, marked=_free("soy|soya")),), tags=("en:soybeans",), listed=re.compile(r"\bsoy", re.I)),
    "sesame": Rule("No sesame", "sesame", (Test(SESAME, marked=_free("sesame")),), tags=("en:sesame-seeds",),
                   listed=re.compile(r"sesame", re.I)),
    "vegetarian": Rule("Vegetarian", "meat or fish", (_MEAT, _FISH, _SHELL), False, BROTHS, VEG_BROTH,
                       re.compile(r"\bfish|shellfish|crustacea|mollus", re.I), ("en:fish", "en:crustaceans", "en:molluscs")),
    "vegan": Rule("Vegan", "animal products", (_MEAT, _FISH, _SHELL, _DAIRY, _EGG, Test(HONEY)), False,
                  re.compile("|".join(p.pattern for p in (BROTHS, LABEL, MIXED))), VEG_BROTH,
                  re.compile(r"\bfish|shellfish|crustacea|mollus|milk|lactose|dairy|\begg", re.I),
                  ("en:fish", "en:crustaceans", "en:molluscs", "en:milk", "en:eggs")),
    "pescatarian": Rule("Pescatarian", "meat", (_MEAT,), False, BROTHS, VEG_BROTH),
    "pork": Rule("No pork", "pork", (Test(PORK, NOT_PORK, re.compile(_VEGGIE)),), False,
                 _any("broth, stock, gravy, refried bean, marshmallow, gummy, gummies, gelatin, shortening, meatball, meatloaf, "
                      "dumpling, wonton, egg roll, ramen, deli, jerky, crust"), VEG_BROTH),
    "alcohol": Rule("No alcohol", "alcohol", (Test(ALCOHOL, NOT_DRINK, re.compile(r"\bnon[\s-]*alcoholic\b|" + _free("alcohol").pattern)),),
                    False, _any("vanilla, vanilla extract, extract, dijon, teriyaki, tiramisu")),
}
MAIN = tuple(RULES)  # the ones to offer one by one


def _words(words: str) -> re.Pattern:
    return _any(words) if words else NOTHING


def _on_a_list(x: Any, f: Any) -> Rule:
    # "Dairy-free Greek yogurt" and "vegan cheddar" aren't the dairy they're named after.
    fine = re.compile(f"{_words(f.fine).pattern}|{SAID_DF.pattern}") if DAIRY.search(f.words) else _words(f.fine)
    tests = RULES[f.like].tests if f.like else (Test(_any(f.words), fine, MARKED_GF if f.key == "wheat" else NOTHING),)
    return Rule(f.name, f.name[0].lower() + f.name[1:], tests, False, _words(f.maybe), _words(f.maybe_fine), part_of=x.key)


RULES.update({f"{x.key}.{f.key}": _on_a_list(x, f) for x in LISTS.values() for f in x.foods})
LEVELS = ("strict", "prefer")
# Restaurants' charts were read for these only (nutrition_places).
CHARTED = {"gluten", "wheat", "dairy"}


def clean_diet(given: Mapping[str, Optional[str]]) -> dict[str, str]:
    """The setting as it is kept: known rules only, in RULES' order."""
    for rule, level in given.items():
        if rule not in RULES:
            raise Wrong(f"there is no diet rule called {rule}; the rules are {', '.join(MAIN)}, and those on a list")
        if level not in (*LEVELS, None, "off"):
            raise Wrong(f"{rule} should be strict, prefer or off")
    return {r: str(given[r]) for r in RULES if given.get(r) in LEVELS}


def at(diet: Mapping[str, str], level: str) -> list[str]:
    return [r for r in RULES if diet.get(r) == level]


def said(rules: Iterable[str], joiner: str = "or") -> str:
    """"gluten, dairy or egg". More than two foods of one long list go by the list's name."""
    rules = list(rules)
    many = {x for x in LISTS if sum(RULES[r].part_of == x for r in rules) > 2}
    nouns = list(dict.fromkeys(LISTS[RULES[r].part_of].noun if RULES[r].part_of in many else RULES[r].noun for r in rules))
    return nouns[0] if len(nouns) == 1 else f"{', '.join(nouns[:-1])} {joiner} {nouns[-1]}" if nouns else ""


def ask_label(diet: Mapping[str, str]) -> str:
    """What to do with a package whose listing names nothing."""
    mine = [r for r in RULES if r in diet]
    return f"Read the package for {said(mine, 'and')}. This lookup can't rule {'it' if len(mine) == 1 else 'them'} out." if mine else ""


def wording(diet: Mapping[str, str]) -> dict[str, str]:
    """What the apps say about the rules, so neither app has its own list."""
    strict = at(diet, "strict")
    names = said(strict)
    listed = f"with no {names} in Kroger's ingredient and allergen lists" if strict else ""
    claim = "Labeled gluten free, " if "gluten" in strict else ""
    checks = (claim + listed if claim else listed.capitalize().replace("kroger", "Kroger")) + ". " if strict else ""
    return {"rule": f"No {names}." if strict else "", "contains": f"has {names}" if strict else "",
            "on_sale": f"At Kroger. {checks}Read the package too, since recipes change.",
            "label": ask_label(diet)}


def find(rule: str, text: str) -> Optional[str]:
    """The word in a clean lower-case text that breaks a rule, whatever the
    maker claims. For ingredient lists, use nutrition_kroger or barcode."""
    return next((w for t in RULES[rule].tests if (w := t.find(text))), None)


def ingredient(name: str, note: str, rules: Iterable[str]) -> dict:
    """{"verdict", "has": {rule: the word}} for these rules."""
    rules = list(rules)
    if not rules:
        return {"verdict": "ok", "has": {}}
    full = PLACED.sub(lambda m: m[1] or " ", SWAPPED_OUT.sub(" ", _clean(name)))
    asks = bool(ASKS.search(full + " " + _clean(note)))
    full = ASKS.sub(" ", full)
    side = ASKS.sub(" ", PLACED.sub(lambda m: m[1] or " ", SWAPPED_OUT.sub(" ", _clean(note))))
    rest = FINE.sub(" ", full)
    has: dict[str, str] = {}
    check, dairy, claimed = asks, full, set()
    for rule in rules:
        r, mine = RULES[rule], CLAIMS[rule].sub(" ", full) if rule in CLAIMS else full
        if rule == "dairy":
            mine = dairy = GF_NO_DAIRY.sub(" ", mine)
        claimed |= {rule} if mine != full else set()
        for t in r.tests:
            word, marked = t.find(SAID_DF.sub(" ", mine) if t is _DAIRY else mine), bool(t.marked.search(full))
            marked = marked and (rule not in claimed or word is not None)
            if word and not marked:
                has.setdefault(rule, word)
            check = check or marked or bool(t.find(side) and not t.marked.search(side) and not (
                t is _DAIRY and MARKED_DF.search(side)))
        check = check or bool(r.maybe.search(r.maybe_fine.sub(" ", mine)))
        if r.allergen:
            left = FINE.sub(" ", mine)
            check = check or bool(LABEL.search(left) or MIXED.search(left) or FINE_PACKAGED.search(mine))
    if has:
        return {"verdict": "no", "has": has}
    if "dairy" in rules and (MARKED_DF.search(dairy) or SAID_DF.search(dairy)):
        check = True
    if check:
        return {"verdict": "check", "has": {}}
    # Known to be plain, or known only for gluten or dairy that isn't avoided
    # here. Naming a meat or a drink doesn't make a dish known: "crepe, with meat".
    known = not MADE.search(NOT_MADE.sub(" ", full)) and (rest != full or any(p.search(rest) for p in (PLAIN, GLUTEN, DAIRY, LABEL)))
    if claimed and not known:
        return {"verdict": "ok" if claimed >= set(rules) else "check", "has": {}}
    return {"verdict": "ok" if known else "unknown", "has": {}}


def recipe(ingredients: Iterable[tuple[str, Optional[str]]], diet: Mapping[str, str],
           shelf: Optional[Callable[[str], Optional[Iterable[str]]]] = None, sold: Optional[Callable[[str], bool]] = None) -> dict:
    """The verdict on a whole recipe, with the ingredients behind it.
    sold: for a name that isn't known, whether everything the store sells under
    it is without what they avoid. That makes it one to read the label of.
    "avoid": the rules it breaks that are only preferences.
    shelf: for a food they have and scanned, the rules its ingredient list
    breaks. That goes before its name, but a clean list still means reading
    the label, never that it's fine."""
    strict, prefer = at(diet, "strict"), at(diet, "prefer")
    out: dict = {"verdict": "ok", "contains": [], "check": [], "unknown": [], "avoid": []}
    seen = 0
    for name, note in ingredients:
        name = (name or "").strip()
        if re.match(r"for (?:the )?\w+$", name.casefold()):  # a heading: "For sauce"
            continue
        seen += 1
        verdict = ingredient(name, note or "", strict)["verdict"]
        listed = shelf(name) if shelf else None
        if verdict == "unknown" and listed is None and sold and sold(name):
            verdict = "check"
        if listed is not None and verdict != "ok":
            verdict = "check"
        if listed is not None and set(listed) & set(strict):
            verdict = "no"
        key = {"no": "contains", "check": "check", "unknown": "unknown"}.get(verdict)
        if key and name not in out[key]:
            out[key].append(name)
        has = ingredient(name, note or "", prefer)["has"] if listed is None else [r for r in listed if r in prefer]
        out["avoid"] += [r for r in has if r not in out["avoid"]]
    out["verdict"] = ("no" if out["contains"] else "unknown" if out["unknown"] or (strict and not seen)
                      else "check" if out["check"] else "ok")
    return out
