# Snap Advisor (Android app)

Watches your Marvel Snap games and shows the best play in a floating bubble at
the start of each of your turns.

## Install

1. Open the [latest release](../../releases/latest) on your phone and tap
   **snap-advisor.apk**.
2. Open the downloaded file. Android will ask you to allow installing apps from
   this source (your browser or file manager). Allow it.
3. If Play Protect warns about an unknown app, choose to install anyway.

New builds install over the old one.

## Use

1. Open Snap Advisor, check your deck (one card per line, names as on Marvel
   Snap Zone), and tap **Start**.
2. The first time, allow **Display over other apps**, then tap Start again.
3. Allow the screen recording. If asked, choose **Entire screen** (or the Marvel
   Snap app).
4. Open Marvel Snap. The bubble updates at the start of each turn. Tap it for
   details, and drag it out of the way.
5. Stop it from the app or its notification.

## Snap and retreat advice

The win chance is an estimate, so the advice is cautious: it only says
**RETREAT** from turn 5 on (or after the opponent snaps), when the estimate is
very low and there's little left that could turn things around. After every
match it compares the win chances it gave with whether you actually won, and
adjusts how strong it assumes your opponents are.

## Helping it read better

Tick **Save a screenshot at the start of each turn** on the main screen. Each
time the advisor gives advice, the frame it read is saved to
*Pictures/SnapAdvisor*. Sending a few games' worth to Claude lets it learn the
numbers and cards it hasn't seen yet. The bubble also shows the turn and energy
it used, so a misread is easy to spot.

## Deck builder

Tap **Deck builder** on the main screen. Tick the cards you own (search helps;
long-press a card to read its ability), then tap **Optimise**. It plays
simulated games with your deck and with one-card swaps, and keeps a swap only
when a longer test confirms it wins more often. Tap **Use this deck** to make the
result your advisor deck (build it in Marvel Snap as well). Cards marked * have
abilities the simulator doesn't model yet, so it may undervalue them.

## How it's built

- `app/src/main/java/com/snapadvisor/`: Kotlin. Screen capture
  (MediaProjection), the bubble, and location names read with Google ML Kit.
- `app/src/main/python/`: the advisor itself (screen reading, card list,
  engine), run inside the app with Chaquopy. `bridge.py` is the interface.
- `.github/workflows/build.yml`: GitHub builds the APK on every push and
  publishes it as the `latest` release.
