# Getting your Apple Watch readings to JARVIS

About five minutes of your time, once. The Shortcut is already built; nothing
needs typing in by hand.

## The easy way: let Claude on your MacBook do it

Open Claude (the desktop app, Code tab) on the MacBook and give it this message:

> Fetch https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple/MAC_SETUP_FOR_CLAUDE.md, read it, and walk me through it.

It signs and installs the Shortcut, opens Apple's password page for you, and then
tells you the two things to do on your iPhone. The rest of this page says the
same thing for doing it yourself.

## Doing it yourself

**1. Install the Shortcut (Mac, 2 minutes).** In Terminal on the MacBook:

```
curl -fsSL https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple/install_on_mac.sh -o /tmp/install_on_mac.sh && bash /tmp/install_on_mac.sh
```

Click **Add Shortcut** when Shortcuts opens. iCloud puts it on your iPhone within
a minute.

**2. Give JARVIS a new iCloud app password (1 minute).** Go to
**account.apple.com** → **Sign-In and Security** → **App-Specific Passwords** →
**+**. Name it `JARVIS` and copy the code Apple shows. Paste it into your
Telegram chat with JARVIS as its own message. He checks it, deletes your message
and replies "Connected to iCloud". This also brings back your calendar and
Reminders.

**3. On your iPhone (2 minutes).**
- Shortcuts app → tap **JARVIS Health** once. Allow everything it asks for
  (Health: **Turn On All**, then **Allow**; Calendar and Files too).
- Shortcuts app → **Automation** → **+** → **App** → **Messages** → **Is Opened**
  → **Run Immediately**, with **Notify When Run** off → **Next** → **JARVIS Health**
  → **Done**.

**4. Wait for the proof.** Within about five minutes JARVIS messages you on
Telegram: **"Your watch is connected, sir"**, followed by your current readings.
Around fifteen minutes later a second message lists your once-a-day readings and
names any that didn't come through.

## How it works

- Every time you open Messages, the Shortcut sends JARVIS your latest heart rate,
  resting heart rate, steps and active calories. If you open Messages every few
  minutes, he's never more than a few minutes behind.
- Once a day, on the first Messages open after 5 AM, it also sends heart rate
  variability, last night's sleep, breathing rate and blood oxygen.
- iPhones don't allow anything to read Health data while the phone is locked,
  which is why it runs when you open an app instead of on a timer. While the phone
  sits locked, JARVIS keeps the last readings he has.
- The readings travel as hidden calendar events dated ten years in the past, so
  they never show in your calendar, widgets or watch. JARVIS deletes each one as
  soon as he's read it.

## What JARVIS does with it

- **"How am I doing physically"** and **"what does my watch say"** compare now
  with your own last 30 days. He needs a week of readings before he knows your
  normal.
- When something is clearly off, he says what he noticed in the morning brief, or
  later that morning if the readings arrive after the brief. That covers a short
  night, a resting heart rate well above your usual, low heart rate variability, a
  raised breathing rate, low blood oxygen, or several nights up past 1 AM. On a
  normal day he says nothing about it.
- He never diagnoses anything. The readings stay on your PC.

## If something doesn't come through

- **No "connected" message:** check that JARVIS replied "Connected to iCloud". On
  the iPhone, **Settings → Apps → Calendar → Default Calendar** must be an iCloud
  calendar. Then open Messages again.
- **One reading missing for days:** tell Claude on the PC which one. It's a
  one-line change to the Shortcut.
- **Sleep missing:** you didn't wear the watch overnight. Nothing to fix.

Sources: Apple's Shortcuts User Guide (personal automations; "Run Immediately"),
Apple's HealthKit documentation (Health data is protected while the device is
locked), and `man shortcuts` on macOS (`shortcuts sign`).
