"""Eating out: orders that a chain's OWN allergen chart lists without milk or
wheat. Written by hand from the pages below; nothing here is fetched live, so
each entry carries the day it was read and the app shows it.

Rules for adding one (each was checked for gluten and dairy):
- The chain's own chart must list every part without wheat/gluten and milk. A
  chart that couldn't be read means the chain isn't added (Wendy's, 2026-12).
- Most US charts mark wheat, not barley or rye, so read the ingredients too.
- "contact" holds everything about traces: shared fryers and grills, glove
  changes, what they can't guarantee. They can hide it, so what an order must
  leave out goes in "ask", and what else there has gluten or dairy in "has".
- What diners say about traces goes in "diners", never in "order" or "contact".
- P.F. Chang's shows why "gluten-free menu" isn't enough: nearly all of it has milk.
- "price" is a third party's figure and always says so; prices differ by store.
- "id" tells a place's orders apart. The first order of a place has none, so
  what they hid or made a favorite before keeps working.
- "made_of" names a part the order's own words don't, such as white meat, so
  the never-eat list can find it.
- Leave a nutrient out when the page doesn't give it. Never say "safe".
"""

PLACES: list[dict] = [
    {
        "place": "Five Guys",
        "price": "About $11 for both (little hamburger $5.40, little fries $5.49, price guide, Apr 2026)",
        "order": "Little hamburger in a lettuce wrap, with lettuce, tomato and onion, and Little fries",
        "contact": "Five Guys says it can't guarantee there is no cross-contact. "
                   "It says the fryers cook nothing but fries. Ask for clean gloves.",
        "ask": "Say no bun and no cheese. Skip the malt vinegar: it is made from "
               "barley, which their chart doesn't mark.",
        "diners": None,
        # Hamburger patty + lettuce + tomatoes + onions + Little Five Guys Style fries
        "amounts": {"energy_kcal": 850, "protein_g": 24, "fiber_g": 8, "sodium_mg": 588},
        "source": "https://www.fiveguys.com/wp-content/uploads/2026/09/"
                  "Five-Guys-US-Nutrition-Allergen-Guide-English-September-2026.pdf",
        "checked": "2026-12-22",
    },
    {
        "place": "Chipotle",
        "order": "Bowl with chicken, brown rice, black beans, fajita vegetables, tomato salsa and lettuce",
        "contact": "Chipotle says foods may touch while an order is made, and items made with corn may have traces "
                   "of gluten. Ask them to change gloves.",
        "has": "Its flour tortillas have gluten, and its cheese, queso and sour cream have dairy.",
        "ask": "Tell them at the start that you avoid gluten and dairy.",
        "diners": None,
        "amounts": {"energy_kcal": 570, "protein_g": 45},
        "source": "https://www.chipotle.com/allergens",
        "checked": "2026-12-22",
    },
    {
        "place": "Chick-fil-A",
        "price": "About $13 (12 nuggets $8.59, medium fruit cup $4.09, price guide, Mar 2026)",
        "order": "12 grilled nuggets and a medium fruit cup. Light, so add something from home",
        "made_of": "chicken breast",
        "contact": "Chick-fil-A says it shares cooking and prep areas and can't promise any food is free of allergens.",
        "has": "Other items there contain milk and wheat.",
        "ask": "Make sure they're the grilled nuggets. The regular ones are breaded.",
        "diners": "On Find Me Gluten Free, staff are said to add an allergy note and change gloves when asked. "
                  "That may be a different location.",
        # 12-count grilled nuggets + medium fruit cup, whose sodium and protein are close to none
        "amounts": {"energy_kcal": 270, "protein_g": 38, "sodium_mg": 660},
        "source": "https://www.chick-fil-a.com/nutrition-allergens",
        "checked": "2026-12-22",
    },
    {
        "place": "Five Guys", "id": "five guys big",
        "price": "About $15 before bacon (hamburger $8.40, little fries $5.49, price guide, Apr 2026)",
        "order": "Bacon hamburger (two patties) in a lettuce wrap, with mayo, lettuce, tomato and onion, and Little fries",
        "contact": "Five Guys says it can't guarantee there is no cross-contact. "
                   "It says the fryers cook nothing but fries. Ask for clean gloves.",
        "ask": "Say no bun and no cheese. Skip the malt vinegar: it is made from "
               "barley, which their chart doesn't mark.",
        "diners": None,
        # 2 patties + 2 pieces of bacon + mayonnaise (supplier S) + Little Five Guys Style fries
        "amounts": {"energy_kcal": 1303, "protein_g": 45, "fiber_g": 8, "sodium_mg": 910},
        "source": "https://www.fiveguys.com/wp-content/uploads/2026/09/"
                  "Five-Guys-US-Nutrition-Allergen-Guide-English-September-2026.pdf",
        "checked": "2026-12-22",
    },
    {
        "place": "Chipotle", "id": "chipotle big",
        "price": "About $18 to $21 (double-protein bowl and guacamole, Speedway menu listing, undated)",
        "order": "Bowl with double chicken, white rice, black beans, fajita vegetables, guacamole and lettuce",
        "contact": "Chipotle says foods may touch while an order is made, and items made with corn may have traces "
                   "of gluten. Ask them to change gloves.",
        "has": "Its flour tortillas have gluten, and its cheese, queso and sour cream have dairy.",
        "ask": "Tell them at the start that you avoid gluten and dairy.",
        "diners": None,
        "amounts": {"energy_kcal": 950, "protein_g": 79, "fiber_g": 15, "sodium_mg": 1700},
        "source": "https://www.chipotle.com/allergens",
        "checked": "2026-12-22",
    },
    {
        "place": "BIBIBOP", "price": "About $10.50 to $12.50 a bowl (price guide, May 2026)",
        "order": "Bowl with purple rice, steak, black beans, roasted sesame broccoli, avocado and egg",
        "contact": "BIBIBOP's nutrition sheet says it can't guarantee against gluten or wheat cross-contact.",
        "has": "BIBIBOP says every item is gluten free.",
        "ask": "Skip the cheese and the Yum Yum sauce, which have dairy. The other sauces have none, "
               "but add 420 to 700 mg of sodium each.",
        "diners": None,
        "amounts": {"energy_kcal": 825, "protein_g": 39, "fiber_g": 8, "sodium_mg": 1165},
        "source": "https://bibibop.com/nutrition/", "checked": "2026-12-22",
    },
    {
        "place": "BIBIBOP", "id": "bibibop salmon", "price": "About $10.50 to $12.50 a bowl (price guide, May 2026)",
        "order": "Bowl with purple rice, miso glazed salmon, roasted sesame broccoli, avocado and pineapple",
        "contact": "BIBIBOP's nutrition sheet says it can't guarantee against gluten or wheat cross-contact.",
        "has": "BIBIBOP says every item is gluten free.",
        "ask": "Skip the cheese and the Yum Yum sauce, which have dairy. The sweet potato noodles have neither, "
               "but 1,110 mg of sodium.",
        "diners": None,
        "amounts": {"energy_kcal": 815, "protein_g": 38, "fiber_g": 7, "sodium_mg": 925},
        "source": "https://bibibop.com/nutrition/", "checked": "2026-12-22",
    },
    {
        # Its file host turns programs away (nutrition_charts), so a person reads this one.
        "place": "Chili's", "id": "chilis margarita chicken", "price": None,
        "order": "Margarita Grilled Chicken, as it comes",
        "made_of": "chicken breast",
        "contact": "Chili's chart says what is in the food, not what it may touch in the kitchen.",
        "ask": "Nothing added, such as cheese or ranch. Its Mexican rice, black beans, asparagus and steamed broccoli "
               "have no gluten or dairy either.",
        "has": "The chart marks soy in this. Its sirloins and salmon have dairy.",
        "diners": None,
        "amounts": {},
        "source": "https://www.chilis.com/nutrition", "checked": "2026-12-26",
    },
    {
        "place": "LongHorn Steakhouse", "price": "About $28 to $29 for the ribeye (price guides, July 2026)",
        "order": "12 oz ribeye and a plain sweet potato",
        "contact": "LongHorn marks everything cooked on its grill as a special risk of touching all allergens, and "
                   "says it has no gluten-free kitchens.",
        "ask": "Order the steak with no butter, the potato plain, and no bread. Ask for the gluten-sensitive guide "
               "and say you avoid dairy too: its steamed broccoli and asparagus have dairy.",
        "diners": None,
        "amounts": {"energy_kcal": 1050, "protein_g": 71, "fiber_g": 9, "sodium_mg": 765},
        "source": "https://media.longhornsteakhouse.com/en_us/pdf/nutrition_allergen_guide.pdf",
        "checked": "2026-12-22",
    },
    {
        "place": "LongHorn Steakhouse", "id": "longhorn sirloin",
        "price": "From about $17.50 (Renegade Sirloin, size not given, price guide, July 2026)",
        "order": "8 oz Renegade Sirloin and a plain sweet potato",
        "contact": "LongHorn marks everything cooked on its grill as a special risk of touching all allergens, and "
                   "says it has no gluten-free kitchens.",
        "ask": "Order the steak with no butter, the potato plain, and no bread. The plain baked potato has no gluten "
               "or dairy either, but 2,370 mg of sodium from its salted skin.",
        "diners": None,
        "amounts": {"energy_kcal": 630, "protein_g": 56, "fiber_g": 9, "sodium_mg": 765},
        "source": "https://media.longhornsteakhouse.com/en_us/pdf/nutrition_allergen_guide.pdf",
        "checked": "2026-12-22",
    },
    {
        "place": "Moe's Southwest Grill", "price": None,
        "order": "Bowl with double white meat chicken, cilantro lime rice, black beans, grilled onions and peppers, "
                 "guacamole and house-made salsa",
        "made_of": "chicken breast",
        "contact": "Moe's says cross-contact may happen. It heats its chips and corn tortillas where it heats the "
                   "flour ones, so leave those off.",
        "ask": "No ground beef, queso, cheese, sour cream or Moe's sauce: they all have milk. "
               "Its allergen chart is from February 2025, so ask whether anything has changed.",
        "diners": None,
        "amounts": {"energy_kcal": 655, "protein_g": 47, "fiber_g": 9, "sodium_mg": 1772},
        "source": "https://www.moes.com/nutrition", "checked": "2026-12-22",
    },
    {
        "place": "P.F. Chang's", "price": "Not found for the gluten-free one. A regular chicken Pad Thai was $28.25 on DoorDash",
        "order": "Half of a gluten-free Pad Thai with chicken, and the other half tomorrow",
        "contact": "P.F. Chang's says it can't guarantee that any item is completely free of allergens.",
        "ask": "Say \"gluten-free Pad Thai\", with no dairy. It is the only gluten-free main without milk: their "
               "gluten-free fried rice, Mongolian beef and spicy chicken all have it. A whole one has 2,740 mg of sodium.",
        "diners": None,
        "amounts": {"energy_kcal": 630, "protein_g": 28, "fiber_g": 4, "sodium_mg": 1370},
        "source": "https://www.pfchangs.com/docs/default-source/pdf/pfc-national-menu-allergens-holiday-2026.pdf",
        "checked": "2026-12-22",
    },
    {
        "place": "Subway", "price": "$11.99 to $13.79 for a protein bowl (Subway's own order pages, two stores)",
        "order": "Protein bowl with grilled chicken, all the vegetables, smashed avocado, mayo, oil and vinegar",
        "made_of": "chicken breast",
        "contact": "Subway says it can't guarantee its items are 100% gluten free, because everything is prepared on "
                   "shared equipment with its bread. Ask for clean gloves and a clean knife.",
        "ask": "No bread, wrap or cheese. The gluten-free bread isn't in their "
               "allergen chart, so whether it has dairy couldn't be checked.",
        "diners": None,
        # footlong grilled chicken + smashed avocado + double mayo + double oil and vinegar; vegetables not counted
        "amounts": {"energy_kcal": 520, "protein_g": 33, "fiber_g": 2, "sodium_mg": 680},
        "source": "https://www.subway.com/en-us/menunutrition/nutrition", "checked": "2026-12-22",
    },
]
