"""Makes the food service's daily totals usable like any other metric, so they
can be set beside sleep, HRV and the rest. Turn it on with
HEALTH_API_EXTENSION=food_metrics.

With an extension module of your own, import these three and merge them in.
"""

# Must match NUTRIENTS in food/nutrition_core.py; tests_food checks. The metric
# is "nutrition_" + field, so it can't be mistaken for a watch metric.
FOOD_FIELDS = [
    "energy_kcal", "protein_g", "fat_g", "sat_fat_g", "carbs_g", "fiber_g", "sugars_g", "added_sugars_g",
    "sodium_mg", "potassium_mg", "calcium_mg", "iron_mg", "magnesium_mg", "zinc_mg", "phosphorus_mg", "selenium_ug",
    "copper_mg", "manganese_mg", "vit_a_rae_ug", "vit_c_mg", "vit_d_ug", "vit_e_mg", "vit_k_ug", "thiamin_mg",
    "riboflavin_mg", "niacin_mg", "pantothenic_mg", "b6_mg", "folate_dfe_ug", "b12_ug", "choline_mg",
    "ala_g", "epa_g", "dha_g", "caffeine_mg", "alcohol_g",
]

EXTRA_METRICS = {f"nutrition_{f}": {"measurement": "NutritionDaily", "field": f} for f in FOOD_FIELDS}
# Logged by hand, so a gap is normal.
EXTRA_CADENCE_DAYS = {"NutritionDaily": None}
EXTRA_STALENESS_DAYS = {"NutritionDaily": 7}
