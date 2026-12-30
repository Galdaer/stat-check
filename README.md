# Stat Check

**Run the numbers on yourself.** Your sleep, heart, activity and food, compared with your own normal, on your own computer.

[Start here](#start-here) · [Phone app, coming soon](#the-phone-app-coming-soon) · [Connect a watch](#connect-your-watch-ring-or-scale) · [Ask Claude](#ask-claude) · [Guides](#guides)

![Claude answering "Is my resting heart rate trending up, and do I sleep better after active days?" using Stat Check](docs/images/claude-terminal.gif)

- **You're compared with yourself.** Your own history, not everyone else's averages, using methods from published research.
- **It says when it doesn't know.** If your data can't settle a question, you're told that instead of given a guess.
- **It stays home.** It runs on your computer and reads what your watch, ring or scale already collects.

*Everything pictured on this page is made-up data, not a real person's.*

> **Not medical advice.** This is a general wellness tool for looking at your own consumer-wearable data. It is not a medical device and does not diagnose, treat, prevent or predict any disease or condition. Wrist-sensor readings are estimates. If you're worried about your health, talk to a qualified clinician.

## The phone app, coming soon

![Four pages of the app: a pixel castle with today's readings, heart rate variability drawn as a mountain range, a day of planned meals, and a recipe with its photo](docs/images/app-coming-soon.png)

![Four more pages: a day's calories over a kitchen table, a well that fills as you drink, a blood pressure chart with a dragon at the high end, and Kroger products picked for a shopping list](docs/images/app-coming-soon-2.png)

**Stat Castle** puts all of this on an Android phone. Your readings are up front, your trends are mountains, and small daily
quests build up a castle and its village.

- **Food and water:** log meals and drinks, scan barcodes, photograph labels, and see your vitamins and minerals.
- **Kitchen:** recipes with a cook mode, a week's meal plan, your pantry, and a shopping list.
- **Kroger:** it suggests products for your list that fit your diet, with prices. Nothing goes in your cart until you add it.
- **Your body:** sleep, heart, blood pressure, readiness and weight.
- **Health records:** medicines, symptoms, blood tests and glucose, with a report to take to your doctor.
- **Your choice of home:** connect it to your own Stat Check, or keep everything on the phone with no server.

It isn't out yet. To hear when it is, choose **Watch**, then **Custom** and **Releases**, at the top of this page. The app itself isn't
in this repository, only the server for it.

## What you can find out

Ask Claude in plain words. These answers are from the made-up data you can load yourself:

| You ask | It finds |
|---|---|
| Does alcohol change my night? | Sleep score 62 after drinking days, 72 after others. HRV drops from 53 to 44 |
| What did that travel week do to me? | Sleep down 25%, resting heart rate up 9%. "A hint, not a finding": it was only 7 days |
| Do I sleep better after active days? | Yes: 76 after active days, 67 after quiet ones |
| Is anything drifting from my normal? | Nothing it can be sure of yet |
| How regular is my sleep? | 84 out of 100, with waking times varying most |

You can also give it bigger jobs: a summary for your doctor, a Sunday review, or a before-and-after for a new training plan.

**[More examples](docs/EXAMPLES.md)**

## What's in it

| | |
|---|---|
| **About 30 analyses** | Readiness, trends, unusual days, links between habits and sleep, before and after. [How each works, with sources](docs/ANALYTICS.md) |
| **What a watch can't tell you** | Home blood pressure, and beat-to-beat HRV from a chest strap |
| **Food** | Full vitamins and minerals, 15 diet settings from gluten-free to vegan, a planner, pantry, shopping list and water |
| **A weight goal** | Gain, maintain or lose, corrected by your own weigh-ins |
| **AI, if you want it** | A read-only connection to your readings for Claude and other assistants |

## Start here

You need Docker with Compose. Make a folder for it and download the install file there:

```bash
mkdir stat-check && cd stat-check && curl -fLO https://github.com/Galdaer/stat-check/releases/latest/download/compose.yml
```

Start it. The first time downloads about 400 MB:

```bash
docker compose up -d
```

Read the setup code from its log:

```bash
docker compose logs stat-check | grep "enter this code"
```

Open `http://127.0.0.1:8018/setup` on the same computer and enter the code. The next pages ask who you are, what you eat and what to
connect, and you can skip any of them. To try it first, choose **Look around with made-up data**: 90 days nobody lived, kept apart
from yours.

<details>
<summary><b>Settings, backups, updates and removing it</b></summary>

- **Change anything later** at `http://127.0.0.1:8018/settings`.
- **Reach it from your phone:** [docs/SECURE_ADDRESS.md](docs/SECURE_ADDRESS.md).
- **Back up** under Settings, **Your data**. It saves one zip of spreadsheet files with everything you logged and everything from your
  watch, and the same page puts it back, also on another computer. Your password, saved keys and Garmin sign-in aren't in it. The file
  holds health information and isn't locked, so keep it somewhere private, and not only on the same computer.
  That page also takes a backup saved in a phone app, with the password it was locked with.
- **Update** in the same folder with `docker compose pull`, then `docker compose up -d`. Back up first.
- **Delete everything** is on the same settings menu.
- **Remove it and all its data:** `docker compose down -v` in that folder.

</details>

This install is still new, so please report anything odd. Already running garmin-grafana? Add Stat Check
[beside it](docs/GARMIN_GRAFANA.md) instead.

## Connect your watch, ring or scale

| | |
|---|---|
| **Garmin** | With a key from Garmin, or your Garmin password |
| **Ultrahuman** | With a key from Ultrahuman |
| **Oura, Whoop, Polar, Withings, Apple Health** | Through Open Wearables, a free program that runs beside it. Oura and Whoop need their own memberships |

Garmin is used every day. The others have only been tested with made-up data, so please report anything odd.
**[Steps for each one](docs/WATCHES.md)**

## Ask Claude

With Stat Check running, add it to Claude Code:

```bash
claude mcp add --transport stdio stat-check -- docker run --rm -i --network stat-check_default -e HEALTH_API_URL=http://stat-check:8011 ghcr.io/galdaer/stat-check-mcp
```

What it looks up goes to Anthropic as part of your chat.
**[Claude Desktop, Open WebUI, and signing in from outside your home](docs/AI_ASSISTANTS.md)**

## Guides

| | |
|---|---|
| [EXAMPLES.md](docs/EXAMPLES.md) | What you can do with it |
| [WATCHES.md](docs/WATCHES.md) | Connecting a device |
| [OTHER_DEVICES.md](docs/OTHER_DEVICES.md) | Oura, Whoop, Polar and Withings, step by step |
| [SECURE_ADDRESS.md](docs/SECURE_ADDRESS.md) | Reaching it from your phone |
| [AI_ASSISTANTS.md](docs/AI_ASSISTANTS.md) | Claude and other assistants |
| [GARMIN_GRAFANA.md](docs/GARMIN_GRAFANA.md) | Adding it to garmin-grafana, every setting, and your own metrics |
| [ANALYTICS.md](docs/ANALYTICS.md) | Every analysis, its method and its limits |
| [FOOD.md](docs/FOOD.md) and [APP_SERVER.md](docs/APP_SERVER.md) | For people writing an app |

## Help and contributing

Ask in [Discussions](https://github.com/Galdaer/stat-check/discussions), and report bugs in
[Issues](https://github.com/Galdaer/stat-check/issues), without real health values you don't want public. Trying a device nobody
has tested is the most useful thing you can do. See [CONTRIBUTING.md](CONTRIBUTING.md).

Garmin data comes through [garmin-grafana](https://github.com/arpanghosh8453/garmin-grafana), and other brands through
[Open Wearables](https://github.com/the-momentum/open-wearables). For training data such as power and cycling dynamics, see
[garmin-grafana-mcp-server](https://github.com/ghighi3f/garmin-grafana-mcp-server).

## License

Dual licensed: [AGPL-3.0](LICENSE-AGPL) for open-source use, or a commercial license for closed-source or hosted use. See [LICENSE](LICENSE).

The data and libraries it uses are credited in [THIRD_PARTY.md](THIRD_PARTY.md).

Garmin, Oura, Whoop and the other brand names belong to their owners. This project isn't affiliated with or endorsed by any of them.
