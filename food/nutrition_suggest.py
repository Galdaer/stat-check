"""What to eat next: leftovers and snacks at home, recipes to cook, and
places to eat out, ranked by what today's food is still short of.

Pure functions over plain data; nutrition_service gathers it. Everything has
to pass nutrition_diet's strict rules first: "no" and "unknown" are left out and counted,
"check" is shown with the labels to read.
"""

from __future__ import annotations

import re
from datetime import date
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from nutrition_core import NUTRIENT_KEYS, NUTRIENT_LABELS, NUTRIENT_UNITS, Totals
from nutrition_diet import CHARTED, RULES, at, find, said, wording
from nutrition_diet import recipe as diet_check
from nutrition_dri import CDRR, MIN_COVERAGE, NUTRIENTS, Reference

SODIUM_LIMIT = CDRR["sodium_mg"]
LOW_SODIUM = 140  # mg a serving, FDA's "low sodium"
LEFTOVER_DAYS = 4  # USDA: cooked leftovers keep 3 to 4 days in the fridge
USE_SOON_DAYS = 3
WORTH_SAYING = 0.10  # of a day's target
MAX_CARDS = 24  # the apps show a few at a time and cycle through the rest
PER_BRAND = 2
CONDIMENT = re.compile(r"\b(?:aioli|sauce \(|dressing|dip|marinade|seasoning|spice mix)\b", re.I)

# Ready-to-eat foods: USDA id, grams in a usual helping, how to say it.
SNACKS = {
    "apple": (171688, 182, "1 apple"), "banana": (173944, 118, "1 banana"), "orange": (746771, 140, "1 orange"),
    "clementine": (168195, 74, "1 clementine"), "pear": (169118, 178, "1 pear"),
    "grape": (2346412, 150, "1 cup of grapes"), "blueberry": (171711, 148, "1 cup of blueberries"),
    "strawberry": (167762, 150, "1 cup of strawberries"), "avocado": (171706, 68, "Half an avocado"),
    "carrot": (170393, 61, "1 carrot"), "almond": (2346393, 28, "A handful of almonds"),
    "walnut": (2346394, 28, "A handful of walnuts"), "cashew": (2707497, 28, "A handful of cashews"),
    "pistachio": (2515379, 28, "A handful of pistachios"), "peanut": (2515376, 28, "A handful of peanuts"),
    "pumpkin seed": (2515380, 28, "A handful of pumpkin seeds"),
}
PACKAGED_SNACKS = {"almond", "walnut", "cashew", "pistachio", "peanut", "pumpkin seed"}
SNACK_WORDS = set("fresh raw organic baby red green black yellow gala fuji honeycrisp pink lady granny smith navel "
                  "seedless ripe large small medium whole salted unsalted roasted shelled hass bag".split())
# Kitchen words that don't change what a food is.
PREP = set("fresh raw organic frozen dried ground chopped minced diced sliced shredded grated peeled crushed cooked "
           "boneless skinless large small medium whole baby ripe extra virgin unsalted salted low sodium reduced "
           "finely thinly freshly packed lightly cold warm can cans canned cup cups tbsp tsp lb oz g kg ml pound "
           "handful pinch clove cloves bunch head stalk stalks of and or the a to taste for optional about plus "
           "homemade store bought good quality yukon gold russet roma divided leaves leaf florets fillet fillets "
           "filet filets kosher sea table thin thick whisked beaten rinsed drained blanched uncooked lean bone in skin on "
           "quart quarts pint generous drizzle drizzles seasoning seasonings".split())
# "Butter" must not match "peanut butter", so these need the whole name.
WHOLE_NAME = {"butter", "milk", "cream", "oil", "sauce", "powder", "vinegar", "flour", "starch", "broth", "stock",
              "seed", "pepper", "paste", "juice", "wine", "mix", "cheese", "noodle", "soup"}
# One name for foods that recipes and pantries call different things. Applied
# to the lower-case text before it is split into words.
ALIASES = [(re.compile(p), to) for p, to in (
    (r"\b(?:crushed )?red pepper flakes?\b|\bcrushed red pepper\b|\bchill?i flakes?\b", "chiliflake"),
    (r"\b(?:scallions?|spring onions?)\b.*", "green onion"),
    (r"\begg (?:yolk|white)s?\b", "egg"),
    (r"\b(?:garlic powder|granulated garlic)\b", "garlicpowder"),
    (r"\bcayenne(?: pepper)?\b", "cayenne"),
    (r"\b(chicken|beef|vegetable) stock\b", r"\1 broth"),
    (r"\bworcestershire(?: sauce)?\b", "worcestershire"),
    (r"\b(?:vegetable|cooking|neutral|canola|frying) oil\b", "plainoil"),
    (r"\b(?:cooked|leftover|day-old|day old)(?=[\w ,-]*\brice\b)", " "),
)]
# Kinds of a food that stand in for each other: basmati is rice, a yellow
# onion is an onion. Not green onions, sweet potatoes or rice vinegar.
KINDS = {"rice": {"basmati", "jasmine", "white", "long", "grain"}, "onion": {"yellow", "white", "red", "sweet"},
         "mushroom": {"cremini", "button", "white", "bella", "portobello"}}
OTHER_FOOD = {"green", "sweet"}  # an onion isn't a green onion, nor a potato a sweet potato
PLAIN_OILS = {("avocado", "oil"), ("peanut", "oil"), ("olive", "oil"), ("canola", "oil")}
ALWAYS_THERE = {"water", "salt", "pepper", "black pepper", "salt pepper", "ice water"}


@lru_cache(maxsize=20_000)  # one page asks about the same few hundred names hundreds of thousands of times
def words(name: str) -> tuple[str, ...]:
    """"2 cloves Garlic, (minced)" -> ("garlic",)"""
    name = re.sub(r"\([^)]*\)?", " ", (name or "").casefold())
    for pattern, to in ALIASES:
        name = pattern.sub(to, name)
    out: list[str] = []
    for w in re.findall(r"[a-zñ]+", name):
        if w in PREP:
            continue
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith("oes"):
            w = w[:-2]
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            w = w[:-1]
        if w not in PREP:
            out.append(w)
    if out and out[-1] in KINDS:
        out = [w for w in out[:-1] if w not in KINDS[out[-1]]] + out[-1:]
    return tuple(out)


def same_food(have: str, need: str) -> bool:
    """Does this pantry food cover that ingredient? "Potatoes" covers "red
    potatoes"; "rice" doesn't cover "rice vinegar". When in doubt, no."""
    h, n = words(have), words(need)
    if not h or not n:
        return False
    if set(h) == set(n) or (n in (("plainoil",), ("oil",)) and h in PLAIN_OILS):
        return True
    return h[-1] == n[-1] and h[-1] not in WHOLE_NAME and set(h) < set(n) and not (set(n) - set(h)) & OTHER_FOOD


GLUTEN_FREE = re.compile(r"\b(?:gf|gluten[\s-]*free)\b", re.I)
NOT_FREE = re.compile(r"\b(?:not|isn't|non)\b[\w\s]{0,20}\b(?:gf|gluten[\s-]*free)\b", re.I)


def covers(item: dict, need: str) -> bool:
    """Does this pantry entry cover the ingredient? One that has to be
    gluten-free is only covered by one whose name or note says it is. "Tamari
    or coconut aminos" takes either."""
    if any(same_food(item["food"], n) for n in [need, *re.split(r"\s+or\s+", need)]):
        return True
    said = f"{item['food']} {item.get('note') or ''}"
    return bool(GLUTEN_FREE.search(need) and GLUTEN_FREE.search(said) and not NOT_FREE.search(said)
                and same_food(GLUTEN_FREE.sub(" ", item["food"]), GLUTEN_FREE.sub(" ", need)))


def on_hand(needs: list[str], pantry: list[dict]) -> dict:
    """Which of a recipe's ingredients the pantry has."""
    missing, soon, total = [], [], 0
    for need in needs:
        w = words(need)
        if " ".join(w) in ALWAYS_THERE or not w:
            continue
        total += 1
        found = [p for p in pantry if covers(p, need)]
        if not found:
            missing.append(need)
        soon += [p for p in found if p["days_left"] is not None
                 and 0 <= p["days_left"] <= USE_SOON_DAYS and p not in soon]
    return {"needed": total, "missing": missing, "use_soon": soon}


# How much 1,000 calories count next to filling one nutrient's whole gap.
KCAL_WORTH = {"gain": 1.0, "lose": 0.0}


class Gaps(dict[str, float]):
    """What's short, by nutrient, and whether they're gaining, losing or neither."""
    goal: Optional[str] = None
    daily: dict[str, float]  # each one's target for a whole day


def gaps(day: Totals, eaten: bool, ref: Reference, own: Optional[dict[str, float]] = None,
         goal: Optional[str] = None) -> "Gaps":
    """What the day is still short of. A nutrient the logged foods mostly
    don't report is skipped: it may not be short at all. own: their targets,
    where they set one that replaces the reference intake."""
    out = Gaps()
    out.goal, out.daily = goal, {}
    for key in NUTRIENTS:
        target = (own or {}).get(key) or ref.targets.get(key)
        if not target or key in ("sodium_mg", "carbs_g") or key not in NUTRIENT_KEYS:
            continue
        if eaten and day.coverage(key) < MIN_COVERAGE:
            continue
        short = target - day.amounts.get(key, 0.0)
        if short > 0:
            out[key], out.daily[key] = short, target
    return out


def _amount(v: float, unit: str) -> str:
    return f"{v:.0f} {unit}" if v >= 10 else f"{v:.1f}".rstrip("0").rstrip(".") + f" {unit}"


def value(amounts: dict[str, float], short: Gaps) -> tuple[float, list[str]]:
    """How much of the day's gaps this fills, and the two best to say."""
    daily = short.daily
    fills = {k: min(amounts.get(k, 0.0), need) / daily[k] for k, need in short.items()}
    best = sorted((k for k in fills if fills[k] >= WORTH_SAYING), key=lambda k: -fills[k])[:2]
    why = [f"{_amount(amounts[k], NUTRIENT_UNITS[k].replace('ug', 'mcg'))} "
           f"{_label(k)}, {100 * amounts[k] / daily[k]:.0f}% of a day" for k in best]
    # Calories count too, so a real meal outranks a rice cake.
    worth = KCAL_WORTH.get(short.goal or "", 0.5)
    return sum(fills.values()) + worth * min(amounts.get("energy_kcal", 0.0), 1000) / 1000, why


def _label(key: str) -> str:
    label = NUTRIENT_LABELS[key]
    return label if re.match(r"(?:Vitamin|[A-Z]\d|[A-Z]{2})", label) else label[0].lower() + label[1:]


def fits_sodium(amounts: dict[str, float], so_far: float) -> bool:
    add = amounts.get("sodium_mg")
    return add is None or add <= LOW_SODIUM or so_far + add <= SODIUM_LIMIT


def labels(needs: list[str]) -> list[str]:
    """"2 1/4 cups chicken broth (GF)" -> "chicken broth", each once."""
    out: list[str] = []
    for need in needs:
        name = re.sub(r"\([^)]*\)?", " ", need)
        name = re.sub(r"^(?:[\s\d/.,+¼½¾⅓⅔-]+(?:(?:cups?|tbsp|tsp|tablespoons?|teaspoons?|cans?|oz|ounces?|lbs?|g|ml)\b\.?)?)+",
                      "", name)
        name = " ".join(name.split()).strip(" ,") or need
        if name.casefold() not in [o.casefold() for o in out]:
            out.append(name)
    return out


def _day(value: Any) -> str:
    """"2026-12-25" -> "Dec 25"."""
    d = date.fromisoformat(str(value)[:10])
    return f"{d:%b} {d.day}"


def card(key: str, title: str, amounts: Optional[dict[str, float]], short: Gaps, **more: Any) -> dict:
    score, why = value(amounts, short) if amounts else (0.0, [])
    out = {"key": key, "title": title, "favorite": False, "score": round(score, 3), "why": why, "notes": [], "check": [], "detail": "",
           "kcal": None, "protein_g": None, "sodium_mg": None}
    if amounts:
        out.update(kcal=amounts.get("energy_kcal"), protein_g=amounts.get("protein_g"),
                   sodium_mg=amounts.get("sodium_mg"), amounts=amounts)
    out.update(more)
    return out


def still_short(short: Gaps) -> list[dict]:
    """The gaps left after everything planned, largest share of a day first."""
    share = {k: need / short.daily[k] for k, need in short.items()}
    return [{"key": k, "label": _label(k), "short": _amount(short[k], NUTRIENT_UNITS[k].replace("ug", "mcg"))}
            for k in sorted(share, key=lambda k: -share[k]) if share[k] >= WORTH_SAYING][:4]


def _ranked(cards: list[dict], prefs: dict[str, str], gaps_first: bool = False, most: int = MAX_CARDS) -> list[dict]:
    """What they can make right now, then favorites; after that, nothing to check
    comes before a label to read, then what fills the most gaps. A brand's
    third product and on wait until every brand has had its turn.
    What a planned meal still needs goes last, even a favorite.
    gaps_first: for snacks, what fills the gaps matters more than a label to check."""
    shown = [{**c, "favorite": prefs.get(c["key"]) == "favorite"} for c in cards if prefs.get(c["key"]) != "hidden"]
    return sorted(shown, key=lambda c: (c.get("save", False), not c.get("ready"), not c["favorite"], bool(c.get("avoid")), c.get("later", False), bool(c["check"]) and not gaps_first,
                                        -c["score"], c["title"]))[:most]


def rather_not(rules: list[str]) -> list[str]:
    return [f"Has {said(rules, 'and')}, which you'd rather avoid"] if rules else []


def places_for(places: list[dict], diet: Mapping[str, str]) -> tuple[list[dict], str]:
    """The orders these rules leave, and what to say about them. The charts
    were read for milk and wheat only. An allergen nobody looked up can't be
    cleared, so it hides the list; meat, pork and alcohol go by the order's words."""
    blind = [r for r in at(diet, "strict") if r not in CHARTED]
    allergens = [r for r in blind if RULES[r].allergen or r == "vegan"]
    if allergens:
        return [], (f"These restaurants were only checked for milk and gluten, not for {said(allergens)}, "
                    "so none are shown.")

    def words_of(p: dict) -> str:
        return f"{p['order']} {p.get('made_of') or ''}".casefold()
    left = [{**p, "avoid": [r for r in at(diet, "prefer") if r not in CHARTED and find(r, words_of(p))]}
            for p in places if not any(find(r, words_of(p)) for r in blind)]
    return left, f"Ask about {said(blind)}: the restaurants were only checked for milk and gluten." if blind else ""


def own_cards(own: list[dict], diet: Mapping[str, str], short: Gaps, sodium: float) -> list[dict]:
    """Their own usual orders. Nobody has checked them, so each card says so,
    and says when its words name something they avoid."""
    out = []
    for o in own:
        if not fits_sodium(o["amounts"], sodium):
            continue
        named = [r for r in diet if find(r, f"{o['place']} {o['order']}".casefold())]
        out.append(card(f"place:own-{o['id']}", o["place"], o["amounts"], short, detail=o["order"], avoid=named,
                        notes=([f"May have {said(named, 'and')}, going by its name"] if named else [])
                        + ["Your own order. Nobody has checked it against your diet." if diet else "Your own order."]
                        + ([] if "sodium_mg" in o["amounts"] else ["You didn't give its sodium."])))
    return out


def off_rules(o: dict) -> list[str]:
    """Why a product from nutrition_kroger.unsuited doesn't fit, in words."""
    return ([f"Has {said(o['breaks'], 'and')}"] if o.get("breaks") else []) + ([f"May contain {said(o['traces'], 'and')}"] if o.get("traces") else []) \
        + ([o["unsure"]] if o.get("unsure") else [])


def _sale_cards(offers: list[dict], short: Gaps, sodium: Optional[float]) -> list[dict]:
    """sodium: what the day has so far, or None to leave nothing out for it."""
    cards: list[tuple[Any, dict]] = []
    brands: dict[str, int] = {}
    for o in offers:
        if sodium is not None and not fits_sodium(o["amounts"], sodium):
            continue
        until = f", until {o['ends']:%b} {o['ends'].day}" if o["ends"] else ""
        cards.append((o["brand"], card(f"kroger:{o['upc']}", o["name"], o["amounts"], short,
                                       detail=f"${o['promo']:.2f}, usually ${o['regular']:.2f}{until}" if o["promo"]
                                       else f"${o['regular']:.2f}, regular price",
                                       notes=rather_not(o.get("avoid") or []), avoid=o.get("avoid") or [],
                                       size=o["size"], image=o.get("image"))))
    out = []
    for brand, c in sorted(cards, key=lambda x: -x[1]["score"]):
        brands[brand] = brands.get(brand, 0) + 1
        c["later"] = brands[brand] > PER_BRAND
        out.append(c)
    return out


def _stem(word: str) -> str:
    """A pattern for a word, singular or plural."""
    word = word.casefold()
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("oes"):
        word = word[:-2]
    elif word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    w = re.escape(word)
    return rf"\b{w[:-1]}(?:y|ies)\b" if w.endswith("y") else rf"\b{w}(?:e?s)?\b"


_NUTS = "almond cashew walnut pecan pistachio hazelnut macadamia filbert pignoli marzipan praline nutella"
_PORK = "bacon ham sausage prosciutto pancetta pepperoni salami chorizo carnitas bratwurst spam lardon"
_BEEF = "steak hamburger burger brisket sirloin ribeye chuck pastrami bresaola veal"
_FISH = "salmon tuna cod tilapia halibut trout sardine anchovy mackerel haddock snapper catfish mahi pollock flounder"
_SHELL = "shrimp prawn crab lobster scallop clam mussel oyster crawfish calamari squid"
_NOT_MEAT = r"turkey|chicken|vegan|veggie|vegetarian|vegetable|plant|mushroom|tofu|bean"
# A group they may type, the foods in it that don't say its name, and the words
# that make one of those something else: turkey bacon isn't pork.
GROUPS: dict[str, list[tuple[str, str]]] = {
    "nut": [(_NUTS + " peanut", "")],
    "tree nut": [(_NUTS, "")],
    "pork": [(_PORK, _NOT_MEAT + "|beef|salmon|duck")],
    "beef": [(_BEEF, _NOT_MEAT + r"|pork|ham\b|salmon|tuna|fish|cauliflower|lamb")],
    "fish": [(_FISH, "")],
    "shellfish": [(_SHELL, "")],
    "seafood": [(_FISH + " " + _SHELL + " fish shellfish", "")],
    "red meat": [(_PORK + " pork", _NOT_MEAT + "|salmon|duck"), (_BEEF + " beef", _NOT_MEAT + "|salmon|tuna|fish|cauliflower"),
                 ("lamb mutton bison venison goat", "cheese")],
    "egg": [("mayo mayonnaise meringue aioli frittata omelet omelette quiche", r"vegan|egg[\s-]*free")],
    "mushroom": [("portobello portabella shiitake cremini bella porcini chanterelle", "")],
    "soy": [("soybean tofu tempeh edamame miso tamari", "")],
    "bean": [("chickpea garbanzo hummus edamame", "")],
    "berry": [("strawberry blueberry raspberry blackberry cranberry boysenberry", "")],
}


# "no bacon", "without nuts", "nut-free": the food isn't in it.
LEFT_OUT = re.compile(r"\b(?:no|without|minus)\s+(?:added\s+)?[^\W\d_]+|\b[^\W\d_]+[\s-]free\b")


def _group(name: str) -> Callable[[str], bool]:
    """Is this one of the foods in the group they named, if they named one?"""
    said = " ".join(re.findall(r"[^\W\d_]+", name.casefold()))
    parts = next((g for title, g in GROUPS.items() if re.fullmatch(_stem_words(title), said)), [])
    checks = [(re.compile("|".join(_stem(w) for w in foods.split())), re.compile(rf"\b(?:{but})") if but else None)
              for foods, but in parts]
    return lambda text: any(has.search(text) and not (but and but.search(text)) for has, but in checks)


def _stem_words(title: str) -> str:
    return " ".join(_stem(w) for w in title.split())


def never_match(never: list[str]) -> Callable[[str], bool]:
    """Is this one of the foods they won't eat? Every word of the name has to
    be there, so "turkey breast" finds USDA's "Turkey, breast, raw", and
    "olives" finds "olive tapenade". A choice such as "breasts or
    thighs" is fine when one side of it is. A group covers what's in it:
    "nuts" finds peanuts and walnuts (GROUPS)."""
    groups = [_group(name) for name in never]
    foods = [[re.compile(_stem(w)) for w in re.findall(r"[^\W\d_]+", name)] for name in never]
    foods = [f for f in foods if f]

    def match(text: str) -> bool:
        text = LEFT_OUT.sub(" ", re.sub(r"broilers? or fryers?", "", text.casefold()))
        choices = re.split(r"\bor\b", text)
        return bool(foods) and all(any(all(w.search(c) for w in food) for food in foods)
                                   or any(g(c) for g in groups) for c in choices)
    return match


def build(today: date, day: Totals, eaten: bool, planned: list[dict], batches: list[dict],
          recipes: Optional[list[dict]], pantry: Optional[list[dict]], snacks: dict[str, dict[str, float]],
          places: list[dict], offers: Optional[list[dict]] = None, own_orders: Sequence[dict] = (), prefs: Optional[list[dict]] = None,
          never: Optional[list[str]] = None, traces_ok: bool = False,
          own: Optional[dict[str, float]] = None, goal: Optional[str] = None, *,
          saved: Optional[Mapping[str, dict]] = None, shelf: Optional[Callable[[str], Optional[Iterable[str]]]] = None,
          others: bool = False, off_diet: Sequence[dict] = (), sold: Optional[Callable[[str], bool]] = None,
          diet: Mapping[str, str], ref: Reference) -> dict:
    """diet: nutrition_diet's rules, "strict" or "prefer". ref: the day's targets for them.
    shelf: what the ingredient lists of scanned pantry foods break (nutrition_diet.recipe).
    sold: whether all the store sells under a name goes without what they avoid (nutrition_diet.recipe).
    saved: nutrition_reserve's notes by card, for food the plan still needs.
    others: also give what doesn't fit, apart from the rest, each with why ("not_for"). off_diet: Kroger's sales that don't.
    goal: "gain" ranks filling food higher, "lose" ignores calories.
    prefs: [{"key", "name", "pref"}], what they hid or made a favorite.
    offers: Kroger's sales, None if they couldn't be read.
    planned: [{"meal", "name", "key" or None, "amounts" or None}] still to eat today.
    batches: [{"key", "batch_id", "name", "left", "cooked_on", "ingredients", "amounts"}].
    recipes: [{"key", "name", "ingredients": [(name, note)], "amounts" or None}],
    None if Tandoor didn't answer; pantry likewise.
    never: foods they won't eat. traces_ok: hide what restaurants say about
    cross-contact. It never lets a food through. own: their targets ({"protein_g": 100})."""
    refuse = never_match(never or [])
    prefs = prefs or []
    pref = {p["key"]: p["pref"] for p in prefs}
    ahead = Totals()
    ahead.add(day)
    for meal in planned:
        for key, amount in (meal["amounts"] or {}).items():
            ahead.amounts[key] = ahead.amounts.get(key, 0.0) + amount
    short, sodium = gaps(ahead, eaten, ref, own, goal), ahead.amounts.get("sodium_mg", 0.0)
    left_out: dict[str, list] = {"contains": [], "unsure": [], "sodium": [], "never": []}

    rest: dict[str, list[dict]] = {"eat_now": [], "cook": [], "on_sale": [], "everyday": [], "eat_out": []}
    never_said, salty = "On your never-eat list", f"Would go over today's {SODIUM_LIMIT:,.0f} mg of sodium"

    def refused(name: str, parts: Iterable[str]) -> bool:
        if any(refuse(p) for p in (name, *parts)):
            left_out["never"].append(name)
            return True
        return False

    def why_not(name: str, verdict: dict, amounts: Optional[dict], parts: Iterable[str], on_plan: bool = False) -> list[str]:
        """What keeps it out, all of it. It's counted under the first."""
        never_eaten, why = refused(name, parts), []
        if never_eaten:
            why.append(never_said)
        if verdict["verdict"] in ("no", "unknown"):
            found = labels(verdict["contains"] or verdict["unknown"])
            why.append(("Has " if verdict["verdict"] == "no" else "Couldn't check ") + (", ".join(found) or "its ingredients"))
            if not never_eaten:
                left_out["contains" if verdict["verdict"] == "no" else "unsure"].append(name)
        # A dish on today's plan is in the day's sodium already.
        if amounts and not on_plan and not fits_sodium(amounts, sodium):
            if not why:
                left_out["sodium"].append(name)
            why.append(salty)
        return why

    if others:
        for o in [*(offers or []), *off_diet]:
            why = ([never_said] if refuse(o["name"]) else []) + off_rules(o) + ([] if fits_sodium(o["amounts"], sodium) else [salty])
            if why:
                rest["on_sale" if o["promo"] else "everyday"] += [{**c, "not_for": why} for c in _sale_cards([o], short, None)]
    if offers is not None:
        offers = [o for o in offers if pref.get(f"kroger:{o['upc']}") != "hidden"
                  # Regular prices are extras, so one they never eat isn't counted as left out.
                  and not (refused(o["name"], ()) if o["promo"] else refuse(o["name"]))]
    on_plan = {m.get("key") for m in planned} - {None}
    now, cook = [], []
    for b in batches:
        verdict = diet_check(b["ingredients"], diet, shelf, sold)
        if b["left"] < 0.25 or CONDIMENT.search(b["name"]):
            continue
        why = why_not(b["name"], verdict, b["amounts"], [n for n, _ in b["ingredients"]], b["key"] in on_plan)
        if why and not others:
            continue
        age, frozen = (today - b["cooked_on"]).days, b.get("frozen") or 0
        out = b.get("room_temp") or 0
        cold = b["left"] - frozen - out
        notes = [f"Cooked {age} days ago. Leftovers keep 3 to 4 days in the fridge, longer if you froze them."] \
            if age > LEFTOVER_DAYS and cold > 0 else [f"Cooked {age} days ago, so check it before you eat it."] \
            if age > LEFTOVER_DAYS and out > 0 else []
        notes += rather_not(verdict["avoid"])
        (rest["eat_now"] if why else now).append(card(b["key"], b["name"], b["amounts"], short, check=labels(verdict["check"]), notes=notes,
                        avoid=verdict["avoid"], not_for=why,
                        detail=f"{b['left']:g} portion{'' if b['left'] == 1 else 's'} left" + (
                            "" if not frozen else ", in the freezer" if cold + out <= 0 else f", {frozen:g} in the freezer") + (
                            "" if not out else ", at room temperature" if cold + frozen <= 0 else f", {out:g} at room temperature"),
                        log={"batch_id": b["batch_id"], "portions": min(1, b["left"])}))
    for item in pantry or []:
        w = [x for x in words(item["food"]) if x not in SNACK_WORDS]
        key = " ".join(w)
        if key not in snacks or (item["days_left"] is not None and item["days_left"] < 0):
            continue
        _id, _grams, title = SNACKS[key]
        why = [never_said] if refused(title, (item["food"],)) else []
        verdict = diet_check([(item["food"], "")], diet, shelf, sold)
        if verdict["contains"]:
            if not why:
                left_out["contains"].append(title)
            listed = [r for r in (shelf(item["food"]) or () if shelf else ()) if r in at(diet, "strict")]
            why.append(f"Has {said(listed, 'and') if listed else ', '.join(labels(verdict['contains']))}")
        if not fits_sodium(snacks[key], sodium):
            why.append(salty)
        if why and not others:
            continue
        soon = item["days_left"] is not None and item["days_left"] <= USE_SOON_DAYS
        if not any(c["title"] == title for c in (*now, *rest["eat_now"])):
            (rest["eat_now"] if why else now).append(card(f"snack:{key}", title, snacks[key], short, detail="Snack, in your pantry",
                            log={"food_id": _id, "grams": _grams},
                            notes=([f"Use by {_day(item['use_by'])}"] if soon else []) + rather_not(verdict["avoid"]),
                            avoid=verdict["avoid"], not_for=why,
                            check=[item["food"]] if key in PACKAGED_SNACKS else []))
    leftovers = {c["key"] for c in (*now, *rest["eat_now"])}
    for r in recipes or []:
        verdict = diet_check(r["ingredients"], diet, shelf, sold)
        if r["key"] in leftovers or CONDIMENT.search(r["name"]):
            continue
        why = why_not(r["name"], verdict, r["amounts"], [n for n, _ in r["ingredients"]])
        if why and (not others or r.get("steps")):
            continue
        have = on_hand([n for n, _ in r["ingredients"]], pantry) if pantry else None
        if r.get("steps") and (have is None or have["missing"]):
            continue  # our own simple dishes are only for what is in the house
        c = card(r["key"], r["name"], r["amounts"], short, check=labels(verdict["check"]),
                 avoid=verdict["avoid"], notes=rather_not(verdict["avoid"]), not_for=why)
        if r.get("steps"):
            c.update(steps=r["steps"], uses=r["measures"], later=True)  # their own recipes come first
            c["notes"].append("A simple dish made up from your pantry, not one of your recipes")
        if not r["amounts"]:
            c["notes"].append("Nutrients not worked out yet")
        if have:
            n = len(have["missing"])
            c["detail"] = "You have everything" if not n else \
                f"You have {have['needed'] - n} of {have['needed']} ingredients"
            c["missing"], c["ready"] = have["missing"], not n
            c["notes"] += [f"Uses your {p['food']}, use by {_day(p['use_by'])}" for p in have["use_soon"]]
            c["score"] = round(c["score"] + 2 * (1 - n / max(have["needed"], 1)) + 0.5 * len(have["use_soon"]), 3)
        (rest["cook"] if why else cook).append(c)
    for c in now + cook + rest["eat_now"] + rest["cook"]:
        if held := (saved or {}).get(c["key"]):
            c["notes"].insert(0, held["note"])
            c["save"] = held["short"]
    # What to leave out of an order only matters to someone who avoids it.
    charted = any(r in diet for r in (*CHARTED, "vegan"))
    # A chart this server read was already matched to the whole diet.
    every_place = list(places)
    read = [p for p in places if p.get("charted")]
    places, eat_out_note = places_for([p for p in places if not p.get("charted")], diet)
    if read and not places and eat_out_note:
        eat_out_note = "Some restaurants aren't shown, because they were only checked for milk and gluten."
    places = places + read
    places = [p for p in places if not refused(
        p["place"], (*re.split(r",|\band\b|\bwith\b", p["order"]), p.get("made_of") or ""))]
    out = [card("place:" + p.get("id", p["place"].casefold()), p["place"], p["amounts"], short, detail=p["order"], check=[],
                price=p.get("price"),
                avoid=p["avoid"], notes=rather_not(p["avoid"]) + ([p["ask"]] if p["ask"] and (charted or diet and p.get("charted")) else [])
                + ([p["has"]] if p.get("has") and (charted or diet and p.get("charted")) else []) + ([] if traces_ok else [p["contact"]])
                + ([f"Diner report, not from the restaurant: {p['diners']}"] if p["diners"] and not traces_ok else [])
                + ([] if "sodium_mg" in p["amounts"] else ["The page this came from doesn't give the sodium."]),
                source=p["source"], checked=p["checked"])
           for p in places if fits_sodium(p["amounts"], sodium)]
    mine = [o for o in own_orders if not refused(o["place"], re.split(r",|\band\b|\bwith\b", o["order"]))]
    out += own_cards(mine, diet, short, sodium)
    left_out["sodium"] += [p["place"] for p in [*places, *mine] if not fits_sodium(p["amounts"], sodium)]
    if others:
        def orders(p: dict) -> tuple[str, ...]:
            return (p["place"], *re.split(r",|\band\b|\bwith\b", p["order"]), p.get("made_of") or "")
        shown = {c["key"] for c in out}
        blind = [r for r in at(diet, "strict") if r not in CHARTED]
        for p in [*every_place, *({**o, "id": f"own-{o['id']}", "source": None, "checked": None} for o in own_orders)]:
            key = "place:" + p.get("id", p["place"].casefold())
            named = [r for r in blind if find(r, f"{p['order']} {p.get('made_of') or ''}".casefold())]
            unread = [r for r in blind if (RULES[r].allergen or r == "vegan") and r not in named]
            why = ([never_said] if any(refuse(x) for x in orders(p)) else []) + ([f"Has {said(named, 'and')}"] if named else []) \
                + ([f"Not checked for {said(unread)}"] if unread and not p.get("charted") else []) + ([] if fits_sodium(p["amounts"], sodium) else [salty])
            if key not in shown:
                rest["eat_out"].append(card(key, p["place"], p["amounts"], short, detail=p["order"], price=p.get("price"), not_for=why,
                                            source=p["source"], checked=p["checked"]))
    return {
        **({"others": {k: _ranked(v, pref, most=len(v)) for k, v in rest.items()}} if others else {}),
        "date": today.isoformat(), "planned": [{"meal": m["meal"], "name": m["name"]} for m in planned],
        "still_short": still_short(short), "wording": {**wording(diet), "eat_out": eat_out_note},
        "eat_now": _ranked(now, pref, gaps_first=True), "cook": _ranked(cook, pref), "eat_out": _ranked(out, pref),
        "on_sale": None if offers is None else _ranked(_sale_cards([o for o in offers if o["promo"]], short, sodium), pref),
        # Regular prices, for whoever ticks the box to see them too.
        "everyday": _ranked(_sale_cards([o for o in offers or [] if not o["promo"]], short, sodium), pref),
        "hidden": [{"key": p["key"], "name": p["name"]} for p in prefs if p["pref"] == "hidden"],
        "left_out": left_out,
        "pantry_items": None if pantry is None else len(pantry), "recipes_read": recipes is not None,
        "sodium_so_far": round(sodium), "sodium_limit": SODIUM_LIMIT,
    }
