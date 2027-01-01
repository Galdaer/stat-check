# Connecting your watch, ring or scale

These are on the settings page, `http://127.0.0.1:8018/settings`, of the
all-in-one install ([Start here](../README.md#start-here)).

| Device | How it connects | Tested with |
|---|---|---|
| Garmin | A key from Garmin, or your Garmin password | A real watch |
| Ultrahuman | A key from Ultrahuman | Ultrahuman's published example |
| Oura, Whoop, Polar, Withings, Apple Health and others | [Open Wearables](OTHER_DEVICES.md), a free program that runs beside it | Made-up data |
| Anything that writes to Android's Health Connect | A phone app that sends it | Made-up data |

If you have a device nobody has tested, please
[say how it went](https://github.com/Galdaer/stat-check/issues).

## Garmin

Connect it under **Your watch**, in one of two ways. Either fetches your last 90 days first, then new data
every few minutes.

- **With a key from Garmin.** This is Garmin's own [Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api/):
  official, free, and for your own use of your own data. You make the key on Garmin's website and paste it in. It lasts a year at
  most, and Garmin emails you before it expires. It leaves out the night's sleep stages in order, heart rate, steps and stress through the day,
  and the lifestyle journal, so the daily rhythm analysis and the journal comparisons have nothing to work with.
- **With your Garmin password,** which brings those too. It goes to Garmin once and isn't kept. The first 90 days usually take 10 to
  20 minutes.

The second way runs
[garmin-grafana](https://github.com/arpanghosh8453/garmin-grafana)'s collector in a container of its own. Garmin doesn't
offer or support reading data this way, and could stop it.

## Ultrahuman

Make a Personal API token on [Ultrahuman's developer page](https://vision.ultrahuman.com/developer-docs) and paste it
under **Other watches and rings**. It brings sleep and its stages, HRV, heart rate, steps, skin temperature, VO2 max, and glucose from
its sensor.

## Oura, Whoop, Polar, Withings and others

[OTHER_DEVICES.md](OTHER_DEVICES.md) has the steps, and what each brand charges.
Stat Check takes the last 90 days, then looks every 10 minutes.

## Health Connect

Android's Health Connect can only be read by an app on the phone, which then
sends it here. That app isn't in this repository. If you write one,
[APP_SERVER.md](APP_SERVER.md) says where to send it.

## Good to know

- HRV comes in two kinds, RMSSD and SDNN (Apple's). They are kept as separate metrics and never mixed.
- Readiness needs HRV and resting heart rate. Without a sleep score, which Apple Watch doesn't send, it uses time asleep.
- One of Ultrahuman, Open Wearables and a phone app can be connected at a time. While a Garmin watch is connected directly, only glucose, blood
  pressure and weight are taken from them.
- Blood pressure counts as taken sitting, and only when the cuff also sent a pulse.
