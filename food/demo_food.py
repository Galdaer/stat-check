"""Made-up recipes, meals, a pantry and a plan for the demo (api/demo_data.py).

Everyday foods with round numbers that are about right for each, entered as
their own foods. Nobody ate any of this. It goes in through the service itself,
into the demo's own database.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

DAYS = 90
KEYS = ("energy_kcal", "protein_g", "fat_g", "sat_fat_g", "carbs_g", "fiber_g", "sugars_g", "added_sugars_g", "sodium_mg", "potassium_mg",
        "calcium_mg", "iron_mg", "magnesium_mg", "vit_c_mg", "vit_d_ug", "vit_k_ug", "folate_dfe_ug", "b12_ug", "choline_mg")
# name: (what one serving is, its grams, then KEYS for 100 g)
FOODS = {
    "Rolled oats": ("1/2 cup", 40, 380, 13, 6.5, 1.2, 68, 10, 1, 0, 5, 360, 52, 4.3, 138, 0, 0, 2, 32, 0, 40),
    "Milk, 2%": ("1 cup", 244, 50, 3.3, 2, 1.2, 4.8, 0, 5, 0, 47, 150, 120, 0, 11, 0, 1.2, 0, 5, .5, 16),
    "Blueberries": ("1 cup", 148, 57, .7, .3, 0, 14.5, 2.4, 10, 0, 1, 77, 6, .3, 6, 9.7, 0, 19, 6, 0, 6),
    "Banana": ("1 medium", 118, 89, 1.1, .3, .1, 23, 2.6, 12, 0, 1, 358, 5, .3, 27, 8.7, 0, .5, 20, 0, 10),
    "Eggs": ("1 large", 50, 143, 12.6, 9.5, 3.1, .7, 0, .4, 0, 142, 138, 56, 1.8, 12, 0, 2, .3, 47, .9, 294),
    "Whole wheat bread": ("1 slice", 36, 250, 12.5, 3.5, .7, 43, 6, 4.5, 3.5, 450, 250, 160, 2.5, 75, 0, 0, 7, 42, 0, 27),
    "Chicken breast": ("4 oz", 113, 120, 22.5, 2.6, .6, 0, 0, 0, 0, 45, 334, 5, .4, 28, 0, 0, 0, 9, .2, 82),
    "Brown rice, dry": ("1/4 cup", 45, 365, 7.5, 2.8, .6, 76, 3.5, .7, 0, 5, 250, 9, 1.3, 116, 0, 0, .6, 23, 0, 30),
    "Black beans, canned": ("1/2 cup", 130, 91, 6, .3, .1, 16.5, 6.9, .2, 0, 230, 308, 35, 1.9, 35, 2.7, 0, 3, 61, 0, 25),
    "Broccoli": ("1 cup", 91, 34, 2.8, .4, .1, 6.6, 2.6, 1.7, 0, 33, 316, 47, .7, 21, 89, 0, 102, 63, 0, 19),
    "Bell pepper": ("1 medium", 119, 28, 1, .3, 0, 6, 2, 4, 0, 3, 211, 7, .4, 12, 127, 0, 5, 46, 0, 6),
    "Salmon": ("4 oz", 113, 208, 20, 13, 3, 0, 0, 0, 0, 59, 363, 9, .3, 27, 4, 11, .5, 26, 3.2, 79),
    "Sweet potato": ("1 medium", 130, 86, 1.6, .1, 0, 20, 3, 4.2, 0, 55, 337, 30, .6, 25, 2.4, 0, 1.8, 11, 0, 12),
    "Olive oil": ("1 tbsp", 14, 884, 0, 100, 14, 0, 0, 0, 0, 2, 1, 1, .6, 0, 0, 0, 60, 0, 0, 0),
    "Lentils, dry": ("1/4 cup", 48, 352, 24.6, 1, .2, 63, 10.7, 2, 0, 6, 677, 35, 6.5, 47, 4.5, 0, 5, 479, 0, 96),
    "Tomatoes, canned": ("1/2 cup", 120, 32, 1.6, .3, 0, 7, 1.9, 4.4, 0, 186, 293, 34, 1.3, 20, 9, 0, 5, 13, 0, 9),
    "Carrots": ("1 medium", 61, 41, .9, .2, 0, 9.6, 2.8, 4.7, 0, 69, 320, 33, .3, 12, 5.9, 0, 13, 19, 0, 9),
    "Greek yogurt, plain": ("3/4 cup", 170, 73, 10, 1.9, 1.2, 3.9, 0, 3.6, 0, 34, 141, 115, 0, 11, 0, 0, 0, 5, .5, 15),
    "Almonds": ("1 oz", 28, 579, 21, 50, 3.8, 21.5, 12.5, 4.4, 0, 1, 733, 269, 3.7, 270, 0, 0, 0, 44, 0, 52),
    "Cheddar cheese": ("1 oz", 28, 403, 23, 33, 19, 3.4, 0, .5, 0, 650, 76, 710, .1, 27, 0, .6, 2.4, 27, 1.1, 17),
    "Dark chocolate": ("1 oz", 28, 600, 7.8, 43, 24, 46, 11, 24, 21, 20, 715, 73, 12, 228, 0, 0, 7, 0, 0, 0),
    "Cola": ("1 can", 370, 42, 0, 0, 0, 10.6, 0, 10.6, 10.6, 4, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0),
}
# name: (servings, minutes, [(food, grams, as written)], steps)
RECIPES = {
    "Overnight oats with blueberries": (2, 10, [("Rolled oats", 100, "1 1/4 cups rolled oats"), ("Milk, 2%", 400, "1 2/3 cups milk"), ("Blueberries", 150, "1 cup blueberries"),
                                               ("Almonds", 30, "1 oz almonds, chopped")], ["Stir the oats and milk together and chill overnight.", "Top with the blueberries and almonds."]),
    "Chicken and black bean rice bowl": (4, 40, [("Chicken breast", 600, "1 1/3 lb chicken breast"), ("Brown rice, dry", 280, "1 1/2 cups brown rice"), ("Black beans, canned", 400, "1 can black beans"),
                                                ("Bell pepper", 240, "2 bell peppers"), ("Olive oil", 28, "2 tbsp olive oil")],
                                         ["Cook the rice.", "Fry the chicken and peppers in the oil until the chicken is cooked through.", "Warm the beans and serve everything over the rice."]),
    "Lentil and tomato soup": (6, 45, [("Lentils, dry", 380, "2 cups lentils"), ("Tomatoes, canned", 800, "2 cans tomatoes"), ("Carrots", 300, "5 carrots, sliced"),
                                      ("Olive oil", 28, "2 tbsp olive oil")], ["Soften the carrots in the oil.", "Add the lentils, tomatoes and 6 cups of water. Simmer until soft, about 35 minutes."]),
    "Baked salmon with sweet potato": (2, 40, [("Salmon", 300, "2 salmon fillets"), ("Sweet potato", 500, "2 large sweet potatoes, cubed"), ("Broccoli", 300, "1 head of broccoli"),
                                              ("Olive oil", 28, "2 tbsp olive oil")], ["Toss the sweet potato in half the oil and bake at 425 F for 15 minutes.",
                                                                                      "Add the salmon, broccoli and the rest of the oil. Bake until the salmon flakes, about 15 minutes."]),
}
DINNERS = ("Chicken and black bean rice bowl", "Lentil and tomato soup", "Baked salmon with sweet potato")
PANTRY = (("Eggs", 9, "piece", "Fridge", 12), ("Milk, 2%", 1, "l", "Fridge", 5), ("Greek yogurt, plain", 2, "cup", "Fridge", 3), ("Bell pepper", 3, "piece", "Fridge", 4),
          ("Salmon", 2, "piece", "Freezer", 60), ("Brown rice, dry", 1, "kg", "Pantry", None), ("Lentils, dry", 500, "g", "Pantry", None), ("Black beans, canned", 3, "can", "Pantry", None),
          ("Rolled oats", 1, "kg", "Pantry", None), ("Almonds", 200, "g", "Pantry", None))


def fill(service: Any, today: date, seed: int = 7) -> None:
    """The last DAYS days, today up to lunch, and a plan for the next few."""
    rng, store, book = random.Random(seed), service.store, service.tandoor()
    foods = {}
    for name, (serving, grams, *per100) in FOODS.items():
        foods[name] = store.add_custom_food(name, dict(zip(KEYS, per100)), [{"description": serving, "grams": grams}])
    recipes = {}
    for name, (servings, minutes, ingredients, steps) in RECIPES.items():
        written = book.request("POST", "recipe/", json={
            "name": name, "description": "Made up for the demo.", "servings": servings, "working_time": minutes, "waiting_time": 0,
            "steps": [{"instruction": s, "order": n, "ingredients": [
                {"food": {"name": f}, "unit": {"name": "g"}, "amount": g, "note": "", "original_text": w, "order": i}
                for i, (f, g, w) in enumerate(ingredients)] if n == 0 else []} for n, s in enumerate(steps)]})
        recipes[name] = (written["id"], store.add_recipe(name, servings, None, None, [
            {"food_id": foods[f], "grams": g, "original_text": w} for f, g, w in ingredients], tandoor_id=written["id"]), servings)

    def cook(name: str, day: date) -> list:
        return [store.add_batch(recipes[name][1], day, 1.0, float(recipes[name][2]), [], None), float(recipes[name][2])]

    def eat(day: date, meal: str, food: str, servings: float = 1) -> None:
        store.add_intake(day, meal, None, foods[food], None, round(FOODS[food][1] * servings, 1), None)

    pot, oats, days = None, None, []
    for ago in range(DAYS, -1, -1):
        day = today - timedelta(days=ago)
        days.append(day)
        if ago and rng.random() < .06:
            continue  # nobody logs every day
        if rng.random() < .6:
            if not oats or oats[1] < 1:
                oats = cook("Overnight oats with blueberries", day)
            store.add_intake(day, "breakfast", oats[0], None, 1.0, None, None)
            oats[1] -= 1
        else:
            eat(day, "breakfast", "Eggs", 2)
            eat(day, "breakfast", "Whole wheat bread", 2)
        for meal in ("lunch", "dinner"):
            if meal == "dinner" and ago == 0:
                continue
            if not pot or pot[1] < 1:
                pot = cook(DINNERS[len(days) // 2 % len(DINNERS)], day)
            much = min(pot[1], rng.choice((1.0, 1.0, 1.5)))
            store.add_intake(day, meal, pot[0], None, much, None, None)
            pot[1] -= much
        if ago:
            for food in rng.sample(("Banana", "Greek yogurt, plain", "Almonds", "Dark chocolate", "Cheddar cheese"), 3):
                eat(day, "snack", food)
            if rng.random() < .3:
                eat(day, "drink", "Cola")
        for n in range(rng.randint(4, 7) if ago else 2):
            store.add_water(day, 350, "Glass of water", f"demo-{day}-{n}")
        if ago:
            store.mark_day(day, True)
    service.stock_pantry([{"food": f, "amount": a, "unit": u, "location": w, "use_by": (today + timedelta(days=d)).isoformat() if d else None}
                          for f, a, u, w, d in PANTRY])
    service.plan_meals([{"date": (today + timedelta(days=d)).isoformat(), "meal": "Dinner", "tandoor_id": recipes[DINNERS[d % len(DINNERS)]][0], "servings": 1}
                        for d in range(5)])
    service.sync_days(days)
