"""Simple one-person dishes made from what a stocked kitchen usually has. Shown under
Cook only when the pantry has every ingredient, and never added to Tandoor.

Grams are for the food as bought (raw meat, dry rice), so nutrients are an
estimate before cooking losses. Each ingredient still goes through
nutrition_diet like any recipe's. (name, FDC id, grams, how to say it)
"""

from __future__ import annotations

RICE, TAMARI, GARLIC, GINGER = 169756, 174278, 169230, 169231
OLIVE_OIL, AVOCADO_OIL, PEANUT_OIL, SESAME_OIL = 171413, 173573, 171410, 171016
SALMON, THIGH, BEEF, EGG = 175167, 2646171, 174763, 171287
POTATO, ONION, BROCCOLI, SPINACH, MUSHROOM = 170027, 790646, 170379, 168462, 169251
CARROT, GREEN_BEANS, SCALLION, QUINOA = 170393, 169961, 170005, 168874

COOK_RICE = "Cook the rice with 1 1/2 times its volume of water, covered, about 15 minutes. Rest it 5 minutes."

IDEAS: list[dict] = [
    {"id": "salmon-rice", "name": "Salmon rice bowl with spinach", "ingredients": [
        ("salmon filet", SALMON, 170, "1 filet, about 6 oz"), ("basmati rice", RICE, 80, "scant 1/2 cup dry"),
        ("baby spinach", SPINACH, 60, "2 big handfuls"), ("avocado oil", AVOCADO_OIL, 14, "1 tbsp"),
        ("tamari", TAMARI, 12, "2 tsp"), ("sesame oil", SESAME_OIL, 5, "1 tsp"), ("ginger", GINGER, 5, "1 tsp grated")],
     "steps": [COOK_RICE, "Sear the salmon in the avocado oil, 4 minutes skin side down and 2 to 3 more, to 145 F.",
               "Wilt the spinach and ginger in the same pan.", "Top the rice and spoon over the tamari and sesame oil."]},
    {"id": "beef-broccoli", "name": "Beef and broccoli over rice", "ingredients": [
        ("beef for stir fry", BEEF, 170, "6 oz"), ("broccoli", BROCCOLI, 150, "about 1 1/2 cups"),
        ("basmati rice", RICE, 80, "scant 1/2 cup dry"), ("peanut oil", PEANUT_OIL, 14, "1 tbsp"),
        ("tamari", TAMARI, 15, "2 1/2 tsp"), ("garlic", GARLIC, 6, "2 cloves"), ("ginger", GINGER, 5, "1 tsp grated"),
        ("cornstarch", 169698, 4, "1 1/2 tsp"), ("honey", 169640, 7, "1 tsp")],
     "steps": [COOK_RICE, "Toss the beef with the cornstarch and half the tamari.",
               "Sear the beef in the oil over high heat, 2 to 3 minutes, and take it out.",
               "Cook the broccoli with a splash of water, covered, 3 minutes. Add the garlic and ginger for 30 seconds.",
               "Return the beef with the honey and the rest of the tamari, and serve over the rice."]},
    {"id": "chicken-potatoes", "name": "Roast chicken thighs, potatoes and green beans", "ingredients": [
        ("chicken thigh", THIGH, 220, "2 thighs"), ("russet potatoes", POTATO, 300, "1 large"),
        ("green beans", GREEN_BEANS, 120, "1 heaping cup"), ("olive oil", OLIVE_OIL, 21, "1 1/2 tbsp"),
        ("garlic", GARLIC, 6, "2 cloves"), ("paprika", None, 0, "1 tsp"), ("thyme", None, 0, "1/2 tsp")],
     "steps": ["Heat the oven to 425 F. Cut the potato into 1-inch pieces.",
               "Toss the potato and chicken with the oil, paprika, thyme and a little salt. Roast 20 minutes.",
               "Stir in the green beans and garlic. Roast 12 to 15 more minutes, until the chicken reaches 165 F."]},
    {"id": "potato-hash", "name": "Potato, mushroom and egg hash", "ingredients": [
        ("russet potatoes", POTATO, 300, "1 large"), ("eggs", EGG, 150, "3"), ("mushrooms", MUSHROOM, 80, "1 cup sliced"),
        ("yellow onion", ONION, 60, "about half"), ("baby spinach", SPINACH, 30, "a handful"),
        ("avocado oil", AVOCADO_OIL, 21, "1 1/2 tbsp"), ("paprika", None, 0, "1/2 tsp")],
     "steps": ["Dice the potato small and microwave it 4 minutes with a splash of water.",
               "Brown it in the oil with the onion and mushrooms, about 10 minutes. Add the paprika and spinach.",
               "Make three wells, crack in the eggs, cover and cook until the whites and yolks are firm."]},
    {"id": "egg-fried-rice", "name": "Egg fried rice", "ingredients": [
        ("basmati rice", RICE, 95, "1/2 cup dry"), ("eggs", EGG, 150, "3"), ("carrot", CARROT, 60, "1, diced small"),
        ("green onions", SCALLION, 30, "2"), ("peanut oil", PEANUT_OIL, 14, "1 tbsp"), ("tamari", TAMARI, 12, "2 tsp"),
        ("sesame oil", SESAME_OIL, 5, "1 tsp")],
     "steps": [COOK_RICE + " Spread it on a plate to cool and dry for 10 minutes.",
               "Scramble the eggs in a little of the oil and take them out.",
               "Fry the carrot 3 minutes in the rest of the oil. Add the rice and leave it to crisp for 2 minutes.",
               "Stir in the tamari, green onions, eggs and sesame oil."]},
    {"id": "coconut-chicken", "name": "Coconut chicken curry", "ingredients": [
        ("chicken thigh", THIGH, 200, "2 thighs, cut up"), ("coconut milk", 170173, 120, "1/2 cup"),
        ("crushed tomatoes", 170501, 120, "1/2 cup"), ("basmati rice", RICE, 80, "scant 1/2 cup dry"),
        ("yellow onion", ONION, 60, "about half"), ("garlic", GARLIC, 6, "2 cloves"), ("ginger", GINGER, 5, "1 tsp grated"),
        ("curry powder", 170924, 4, "2 tsp"), ("avocado oil", AVOCADO_OIL, 7, "1/2 tbsp")],
     "steps": [COOK_RICE, "Soften the onion in the oil, then add the garlic, ginger and curry powder for 1 minute.",
               "Add the chicken, tomatoes and coconut milk. Simmer 15 minutes, until the chicken reaches 165 F."]},
    {"id": "quinoa-bowl", "name": "Quinoa bowl with eggs and cashews", "ingredients": [
        ("quinoa", QUINOA, 85, "1/2 cup dry"), ("eggs", EGG, 100, "2"), ("baby spinach", SPINACH, 60, "2 big handfuls"),
        ("mushrooms", MUSHROOM, 100, "1 heaping cup"), ("salted cashews", 169421, 28, "a handful"),
        ("olive oil", OLIVE_OIL, 14, "1 tbsp"), ("garlic", GARLIC, 3, "1 clove")],
     "steps": ["Rinse the quinoa and simmer it in twice its volume of water, covered, 15 minutes.",
               "Brown the mushrooms in the oil, then add the garlic and spinach until it wilts.",
               "Boil the eggs 10 minutes, or fry them until the yolks are firm. Pile everything up and add the cashews."]},
    {"id": "cashew-chicken", "name": "Honey cashew chicken", "ingredients": [
        ("chicken thigh", THIGH, 200, "2 thighs, cut up"), ("salted cashews", 169421, 35, "1/4 cup"),
        ("broccoli", BROCCOLI, 150, "about 1 1/2 cups"), ("basmati rice", RICE, 80, "scant 1/2 cup dry"),
        ("honey", 169640, 14, "2 tsp"), ("tamari", TAMARI, 15, "2 1/2 tsp"), ("garlic", GARLIC, 6, "2 cloves"),
        ("peanut oil", PEANUT_OIL, 10, "2 tsp")],
     "steps": [COOK_RICE, "Brown the chicken in the oil, 7 to 8 minutes, to 165 F.",
               "Add the broccoli and a splash of water, cover, 3 minutes.",
               "Stir in the garlic, honey, tamari and cashews for a minute and serve over the rice."]},
]
FOOD_IDS = sorted({i[1] for idea in IDEAS for i in idea["ingredients"] if i[1]})
