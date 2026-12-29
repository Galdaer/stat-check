"""Diets that are a long list of foods: low FODMAP and low histamine.

Each food is a diet rule of its own ("fodmap.garlic"), so it is always avoided,
avoided when possible, or off, like gluten. nutrition_diet makes the rules.

Published lists disagree, so none is copied. "named" counts how many of the
published lists below name a food, and that sets where it starts:
more than half, always; fewer, when possible; few, off. The person has the
last word on each. A few foods aren't counted because they are what the diet is
about by definition: sorbitol is a polyol, the P in FODMAP.

FODMAP, five published tables:
  Sultan 2022, 10.5056/jnm22035 (any of its cultural diets)
  A review in children and adults, 2023, 10.3390/nu15102295
  Catassi 2017, 10.3390/nu9030292
  A protocol used in Fabry disease, 2023, 10.3390/nu15030658
  A study in celiac disease, 2018, 10.3390/nu10111769
That lists disagree on a fifth of foods: 10.17235/reed.2022.8463/2021.

Histamine, the ten diets compared in Sanchez-Perez 2021, 10.3390/nu13051395,
figure 1. It found that measured histamine explains only a third of the foods.

These go by names. How much of a food is fine isn't known here, and nothing may
say a food is safe or low.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Food:
    """words, fine, maybe: comma-separated, as in nutrition_diet. fine: names with one of the
    words that aren't it. maybe: what often has it unsaid, so the label decides.
    like: a rule whose words are used instead. named: None when it's so by definition."""
    key: str
    name: str
    named: Optional[int]
    words: str = ""
    fine: str = ""
    maybe: str = ""
    maybe_fine: str = ""
    like: str = ""
    note: str = ""


@dataclass(frozen=True)
class FoodList:
    key: str
    name: str
    noun: str
    of: int  # how many published lists were counted
    some: int  # named by this many or more, it starts at "prefer"
    about: tuple[str, ...]
    sources: tuple[tuple[str, str], ...]
    foods: tuple[Food, ...]

    def start(self, food: Food) -> str:
        return "strict" if food.named is None or food.named * 2 > self.of else "prefer" if food.named >= self.some else "off"


PLANT_MILK = ("coconut milk, almond milk, soy milk, rice milk, cashew milk, oat milk, hemp milk, dairy free milk, non dairy milk, "
              "lactose free milk, lactose free yogurt, lactose free cream, lactose free ice cream, lactaid, coconut cream, coconut yogurt, "
              "dairy free yogurt, dairy free ice cream, vegan yogurt, cream of tartar, cream of coconut")
UNSAID = ("broth, stock, bouillon, soup, gravy, seasoning, spice mix, spice blend, rub, marinade, sauce, salsa, dressing, sausage, "
          "meatball, hummus, pesto, curry powder, curry paste, taco mix, ranch, stuffing, natural flavor, spices")
UNSAID_FINE = "soy sauce, fish sauce, hot sauce, oyster sauce, applesauce, cranberry sauce, chocolate sauce"

FODMAP = FoodList(
    "fodmap", "Low FODMAP", "high-FODMAP foods", 5, 2,
    ("FODMAPs are sugars and fibers that some people's guts absorb poorly. Leaving them out helps many people with IBS.",
     "It's meant to be strict for a few weeks only. Then foods come back one at a time to find the ones that bother you, best with a dietitian's help. "
     "Change a food here as you learn.",
     "How much you eat matters, and the app can't judge that. Published lists also disagree on about 1 food in 5."),
    (("The 3-phase FODMAP diet in practice, 2022", "10.5056/jnm22035"), ("Review of low FODMAP diets, 2023", "10.3390/nu15102295"), ("The low FODMAP diet: question marks, 2017", "10.3390/nu9030292"),
     ("A clinic's low FODMAP protocol, 2023", "10.3390/nu15030658"), ("FODMAPs in gluten-free diets, 2018", "10.3390/nu10111769"),
     ("How lists differ, 2022", "10.17235/reed.2022.8463/2021")),
    (Food("garlic", "Garlic", 5, "garlic, aioli", "garlic infused oil, garlic infused olive oil, garlic olive oil, garlic oil, garlic flavored oil", UNSAID, UNSAID_FINE,
          note="Oil flavored with garlic isn't counted. Mixes and sauces often have garlic without saying so in their name."),
     Food("onion", "Onions and shallots", 5, "onion, shallot", "green onion, spring onion, onion infused oil, onion infused olive oil", UNSAID, UNSAID_FINE),
     Food("scallion", "Scallions", 3, "scallion, green onion, spring onion", note="Lists often allow the green part."),
     Food("leek", "Leeks", 3, "leek"),
     Food("wheat", "Wheat, rye and barley", 5,
          "wheat, flour, rye, barley, bread, breadcrumb, panko, crust, crouton, naan, pita, bagel, biscuit, cracker, pasta, spaghetti, macaroni, noodle, orzo, "
          "ramen, udon, couscous, bulgur, farro, semolina, seitan, cornbread, muffin mix, pancake mix, cake mix, puff pastry, pastry, dumpling, wonton, flour tortilla",
          "buckwheat, rice flour, almond flour, coconut flour, corn flour, tapioca flour, potato flour, rice noodle, glass noodle, rice cracker, rice pasta, rye whiskey, baking soda, everything but the bagel, everything bagel seasoning, everything bagel spice, bagel seasoning",
          note="A gluten-free version still needs its label read: some have honey, inulin or added fructose."),
     Food("beans", "Beans, lentils and chickpeas", 4, "bean, lentil, chickpea, garbanzo, hummus, falafel, split pea, black eyed pea, dal, dhal, chana, chickpea flour, lupin",
          "green bean, string bean, french bean, vanilla bean, coffee bean, cocoa bean, cacao bean, bean sprout, jelly bean, soy bean, castor bean"),
     Food("peas", "Peas and snow peas", 3, "pea, snow pea, snap pea, sugar snap", "split pea, black eyed pea, pea shoot"),
     Food("soy", "Soybeans and soy milk", 4, "soybean, soy bean, edamame, soy milk, silken tofu, soy flour, tvp, textured vegetable protein",
          "soybean oil, soy bean oil, soybean lecithin", note="Soy sauce and firm tofu are listed as low, so they aren't counted."),
     Food("milk", "Milk, cream, yogurt and ice cream", 5, "milk, buttermilk, cream, half and half, ice cream, yogurt, yoghurt, kefir, custard, pudding, whey, milkshake",
          PLANT_MILK + ", cream cheese, milk thistle", note="Lactose-free ones aren't counted."),
     Food("soft_cheese", "Soft cheese", 4, "ricotta, cottage cheese, cream cheese, mascarpone, queso fresco, soft cheese, farmer cheese, burrata",
          "dairy free cream cheese, vegan cream cheese, vegan ricotta, lactose free cream cheese, lactose free cottage cheese", note="Aged hard cheese isn't counted."),
     Food("mushroom", "Mushrooms", 5, "mushroom, portobello, portabella, shiitake, cremini, porcini, chanterelle"),
     Food("asparagus", "Asparagus", 4, "asparagus"),
     Food("cauliflower", "Cauliflower", 3, "cauliflower"),
     Food("artichoke", "Artichokes", 3, "artichoke, sunchoke"),
     Food("cabbage", "Cabbage", 3, "cabbage, coleslaw, sauerkraut", "napa cabbage, chinese cabbage"),
     Food("beet", "Beets", 3, "beet, beetroot", "beet sugar, sugar beet"),
     Food("broccoli", "Broccoli", 3, "broccoli, broccolini"),
     Food("apple", "Apples", 5, "apple, applesauce, cider, apple juice", "apple cider vinegar, cider vinegar, apple pie spice, custard apple"),
     Food("pear", "Pears", 5, "pear", "prickly pear"),
     Food("mango", "Mangoes", 5, "mango, mangoe"),
     Food("watermelon", "Watermelon", 4, "watermelon", "watermelon radish"),
     Food("peach", "Peaches and nectarines", 4, "peach, nectarine"),
     Food("plum", "Plums and prunes", 4, "plum, prune", "plum tomato, plum tomatoe"),
     Food("fig", "Figs", 4, "fig"),
     Food("cherry", "Cherries", 3, "cherry, cherries", "cherry tomato, cherry tomatoe, cherry pepper"),
     Food("apricot", "Apricots", 3, "apricot"),
     Food("blackberry", "Blackberries", 3, "blackberry, blackberries"),
     Food("persimmon", "Persimmons", 3, "persimmon"),
     Food("avocado", "Avocado", 3, "avocado, guacamole", "avocado oil"),
     Food("dried_fruit", "Dates, raisins and other dried fruit", 3, "dates, medjool, date syrup, date paste, raisin, sultana, dried fruit, trail mix, mincemeat"),
     Food("cashew", "Cashews and pistachios", 4, "cashew, pistachio"),
     Food("honey", "Honey", 3, "honey", "honeydew, honey dew, honeycrisp"),
     Food("fructose", "Agave and high-fructose corn syrup", None, "agave, fructose, high fructose corn syrup, fructose syrup, corn syrup solid, fruit juice concentrate"),
     Food("polyol", "Sugar alcohols", None, "sorbitol, mannitol, xylitol, maltitol, isomalt, lactitol, sugar alcohol", maybe="sugar free, chewing gum, protein bar",
          note="In sugar-free gum, candy and some bars."),
     Food("inulin", "Inulin and chicory root", None, "inulin, chicory, oligofructose, fructooligosaccharide, fructo oligosaccharide", maybe="protein bar, fiber bar, granola bar",
          note="A fiber added to many bars, cereals and yogurts."),
     Food("molasses", "Molasses", 2, "molasses, treacle"),
     Food("banana", "Ripe bananas", 2, "banana, plantain chip", "banana pepper, banana shallot, banana squash", note="Firm, less ripe ones are usually listed as low."),
     Food("coconut_milk", "Coconut milk and cream", 2, "coconut milk, coconut cream, cream of coconut"),
     Food("green_pepper", "Green bell peppers", 2, "green pepper, green bell pepper, green capsicum"),
     Food("okra", "Okra", 2, "okra"),
     Food("pomegranate", "Pomegranate", 2, "pomegranate, grenadine"),
     Food("jackfruit", "Jackfruit", 2, "jackfruit"),
     Food("lychee", "Lychees", 2, "lychee, litchi, lychees"),
     Food("almond", "Almonds", 1, "almond, marzipan, frangipane", "almond milk, almond extract"),
     Food("sweet_potato", "Sweet potatoes", 1, "sweet potato, sweet potatoe, yam"),
     Food("zucchini", "Zucchini", 1, "zucchini, courgette"),
     Food("eggplant", "Eggplant", 1, "eggplant, aubergine, baba ganoush"),
     Food("brussels", "Brussels sprouts", 1, "brussels sprout, brussel sprout")))

HISTAMINE = FoodList(
    "histamine", "Low histamine", "foods often listed as high in histamine", 10, 4,
    ("Some people break down histamine poorly, and it builds up in food that is fermented, aged or stored for long.",
     "These lists agree on little. Of 10 published diets, all named wine, beer, aged cheese and dry sausage, and most other foods were in half of them or fewer. "
     "Measured histamine explained only about a third.",
     "Freshness matters as much as the food: fresh fish and meat had little or none, and old ones can have a lot. The app can't tell how fresh something is."),
    (("Ten low-histamine diets compared, 2021", "10.3390/nu13051395"),),
    (Food("wine", "Wine", 10, "wine, champagne, prosecco, sherry, marsala, madeira, vermouth, sangria", "wine vinegar, sherry vinegar, champagne vinegar, champagne mango"),
     Food("beer", "Beer", 10, "beer, ale, lager, stout, porter, malt liquor", "root beer, ginger beer, ginger ale"),
     Food("aged_cheese", "Aged and grated cheese", 10,
          "cheddar, parmesan, parmigiano, pecorino, romano, gouda, gruyere, swiss cheese, blue cheese, gorgonzola, stilton, roquefort, manchego, asiago, provolone, "
          "emmental, colby, monterey jack, pepper jack, grated cheese, shredded cheese, aged cheese, hard cheese, camembert, brie",
          "vegan cheddar, vegan parmesan, dairy free cheddar, dairy free parmesan, dairy free cheese, vegan cheese, romano bean, romano tomato", "cheese, queso, pizza",
          "cream cheese, cottage cheese, vegan cheese, dairy free cheese"),
     Food("dry_sausage", "Salami and other dry sausage", 10, "salami, pepperoni, chorizo, soppressata, summer sausage, dry sausage, nduja, landjager, saucisson, snack stick", maybe="sausage, pizza"),
     Food("fish", "Fish", 9, like="fish", note="Tuna, mackerel, sardines and anchovies build it up fastest."),
     Food("tomato", "Tomatoes", 9, "tomato, tomatoe, ketchup, marinara, passata, pasta sauce, pizza sauce, salsa, pico de gallo, bruschetta", "salsa verde",
          "pizza, barbecue sauce, bbq sauce, chili sauce, enchilada sauce, cocktail sauce"),
     Food("spinach", "Spinach", 8, "spinach"),
     Food("sauerkraut", "Sauerkraut and kimchi", 7, "sauerkraut, kimchi, pickled cabbage"),
     Food("citrus", "Citrus fruit", 6, "orange, lemon, lime, grapefruit, mandarin, clementine, tangerine, satsuma, citrus, yuzu, pomelo",
          "orange bell pepper, orange pepper, orange cauliflower, lemon thyme, lemon balm, lemon basil, lemon verbena, lemon grass"),
     Food("strawberry", "Strawberries", 6, "strawberry, strawberries"),
     Food("chocolate", "Chocolate and cocoa", 6, "chocolate, cocoa, cacao, nutella"),
     Food("fermented_soy", "Soy sauce, miso and other fermented soy", 4, "soy sauce, shoyu, tamari, miso, tempeh, natto, teriyaki, hoisin, gochujang, doenjang, black bean sauce"),
     Food("egg", "Eggs", 4, like="egg"),
     Food("yogurt", "Yogurt", 4, "yogurt, yoghurt, kefir, tzatziki", "coconut yogurt, dairy free yogurt, vegan yogurt"),
     Food("pineapple", "Pineapple", 4, "pineapple"),
     Food("banana", "Bananas", 4, "banana", "banana pepper, banana shallot, banana squash"),
     Food("red_berries", "Raspberries and other red berries", 4, "raspberry, raspberries, blackberry, blackberries, cranberry, cranberries, red currant"),
     Food("meat", "Fresh meat", 3, like="pescatarian", note="Fresh meat had none when it was measured."),
     Food("eggplant", "Eggplant", 3, "eggplant, aubergine, baba ganoush", note="Few lists name it, but histamine was found in it when it was measured."),
     Food("avocado", "Avocado", 3, "avocado, guacamole", "avocado oil"),
     Food("shellfish", "Shellfish", 3, like="shellfish"),
     Food("cured_meat", "Bacon, ham and other cured meat", 2, "bacon, ham, prosciutto, pancetta, pastrami, deli, lunch meat, jerky, hot dog, corned beef, bresaola"),
     Food("pumpkin", "Pumpkin", 2, "pumpkin", "pumpkin seed, pumpkin spice, pumpkin pie spice"),
     Food("nuts", "Nuts", 2, like="tree_nuts"),
     Food("plum", "Plums", 2, "plum, prune", "plum tomato, plum tomatoe"),
     Food("kiwi", "Kiwi", 2, "kiwi, kiwifruit"),
     Food("papaya", "Papaya", 2, "papaya"),
     Food("tea", "Tea", 2, "tea, matcha, kombucha"),
     Food("olives", "Olives", 1, "olive, tapenade", "olive oil"),
     Food("soybeans", "Soybeans and tofu", 1, "soybean, soy bean, edamame, tofu, soy milk, soy flour", "soybean oil, soy bean oil"),
     Food("grapes", "Grapes and raisins", 1, "grape, raisin", "grape tomato, grape tomatoe, grape seed"),
     Food("cherry", "Cherries", 1, "cherry, cherries", "cherry tomato, cherry tomatoe, cherry pepper"),
     Food("apricot", "Apricots", 1, "apricot"),
     Food("milk", "Milk", 1, "milk, buttermilk, half and half", PLANT_MILK.replace("lactose free milk, ", "") + ", milk chocolate")))

LISTS = {x.key: x for x in (FODMAP, HISTAMINE)}


def shown() -> list[dict]:
    """For the pages where someone sets each food."""
    return [{"key": x.key, "name": x.name, "of": x.of, "about": list(x.about), "sources": [{"name": n, "url": f"https://doi.org/{doi}"} for n, doi in x.sources],
             "foods": [{"key": f"{x.key}.{f.key}", "name": f.name, "named": f.named, "note": f.note, "start": x.start(f)} for f in x.foods]} for x in LISTS.values()]
