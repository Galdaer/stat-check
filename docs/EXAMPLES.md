# What you can do with it

The answers here are real output from Stat Check's made-up data: 90 days that
nobody lived, with a travel week and a few habits built in. You can load the
same data yourself from the settings page (**Look around with made-up data**),
where the numbers move a little from day to day.

## Questions for Claude

Ask in your own words. It picks the analyses and can combine several.

**Habits**

| Ask | What came back |
|---|---|
| Does alcohol change my night? | After drinking days (11 of 70), sleep score averaged 62 instead of 72, overnight HRV 44 instead of 53, and resting heart rate was 2 beats higher |
| Do I sleep better after active days? | Yes: 76 after active days, 67 after quiet ones |
| Does my caffeine or sodium show up in my sleep? | No link found in 82 days, for either |
| Do more steps mean better sleep the next night? | A weak link, and the full range of likely answers is above zero |

The first needs Garmin's lifestyle journal, which comes with the password sign-in and not with a Garmin key. The third
needs meals logged from a phone app.

**Events**

| Ask | What came back |
|---|---|
| What did the travel week do to me? | Sleep score down 25%, HRV down 22%, resting heart rate up 9%, steps down 57%. With only 7 days, it calls that a hint and not a finding |
| Is anything drifting from my normal this week? | Nothing it can be sure of. Resting heart rate and HRV both look better, but 7 days can't settle it |

**Everyday**

| Ask | What came back |
|---|---|
| How ready am I today? | Typical: HRV and resting heart rate a bit better than usual, sleep average |
| How regular is my sleep? | 84 out of 100. Asleep around 10:59 PM, give or take 35 minutes, and awake around 6:07 AM, give or take 54 |
| Are my weekends different? | Not for sleep: 71 on weekend nights, 72 on weeknights |
| How often did I score 70 or more last month? | 18 of 30 nights |
| Is my resting heart rate going up? | It can't tell: 53.0 now, 52.9 the month before |

**Bigger jobs to hand it**

- "Write a one-page summary of my last three months for my doctor, with averages and how many readings each one has."
- "Every Sunday I want a short review. What changed this week, and is any of it more than my usual ups and downs?"
- "I'm starting a new training plan Monday. In four weeks, compare it with the four weeks before."
- "Find which of my habits has the clearest link to my sleep, and tell me which ones have too little data."

## Comparing before and after

Mark a period, such as a trip, an illness, a new job or a new medicine, and compare
it with the four weeks before it. This works beside garmin-grafana, or from an app:

```bash
curl -X POST http://localhost:8011/annotation -H "Content-Type: application/json" \
  -d '{"text": "New job", "date": "2026-11-02", "end_date": "2026-11-29"}'
curl "http://localhost:8011/health-period-comparison?start_date=2026-11-02&end_date=2026-11-29"
```

It shows that something changed at the same time, not that one caused the other.

## What it gives a phone app

Food, logging and planning are the server's side of a phone app. **No app is in this
repository**, so for now these are for people writing one ([APP_SERVER.md](APP_SERVER.md)).

- **What am I short of?** Calories, protein, vitamins, minerals and more (36 in all), with targets for your age and sex. From the made-up data:
  "still short of vitamin D, vitamin K, calcium and iron".
- **What should I eat now?** Leftovers, pantry snacks, recipes and restaurant items, ranked by what they add. From the
  made-up data: baked salmon with sweet potato covers a day of vitamin D and vitamin K, but it says to save it, because
  it's Tuesday's dinner.
- **Can I eat this?** Scan a barcode or open a restaurant's menu, and see what fits your diet. Foods it can't be sure of
  are treated as not fitting.
- **Plan my week.** A week of dinners from your own recipes that uses up leftovers, fills nutrient gaps, and puts what's
  missing on a shopping list, with Kroger prices if you connect it.
- **How much should I eat?** For someone 60 kg who wants to gain slowly, about 2,320 calories a day to start, with the honest
  range around it. Your own weigh-ins narrow that over about four weeks.
- **How much should I drink?** Worked out from age, sex, height, weight and activity.
- **Small quests** for tomorrow from what you were short of today. None ever rewards eating less.
- **Your morning in one place:** weigh-in, chest-strap reading, blood pressure and how you feel.

## Without an app or an assistant

Every analysis is also a plain web address that returns JSON, so it can feed Grafana, Home Assistant, a
spreadsheet or a script. Beside garmin-grafana, `http://localhost:8011/docs` lists them all with a form to try each:

```bash
curl "http://localhost:8011/health-lifestyle-effects"
curl "http://localhost:8011/health-correlation?metric_a=totalSteps&metric_b=sleepScore&max_lag_days=3"
```
