# Getting your Apple Watch readings to JARVIS

Two things, about ten minutes total. You only do this once.

## 1. Give JARVIS a fresh iCloud password (2 minutes)

Apple has been turning JARVIS's iCloud sign-in away, so your calendar and Reminders
haven't been reaching him either. This fixes both.

1. On any browser, go to **account.apple.com** and sign in.
2. **Sign-In and Security** → **App-Specific Passwords** → **+**.
3. Name it `JARVIS`. Apple shows a password like `abcd-efgh-ijkl-mnop`.
4. In your Telegram chat with JARVIS, send:
   `/icloud your-apple-id@example.com abcd-efgh-ijkl-mnop`
   (your real Apple ID email and the password Apple just showed you).
   JARVIS deletes that message from the chat as soon as he has stored it.

Say **"run diagnostics"** afterwards. The iCloud line should no longer say Apple
is refusing the sign-in.

## 2. One daily Shortcut on your iPhone (8 minutes)

The watch's readings go into a calendar event every morning. JARVIS reads it and
never shows it as part of your day.

**First, make the calendar:** Calendar app → **Calendars** → **Add Calendar** →
name it exactly **JARVIS Health** (put it in iCloud, not "On My iPhone").

**Then the automation:** Shortcuts app → **Automation** → **+** →
**Time of Day** → **7:00 AM** (before the 7:30 morning brief, so it can use them), **Daily** → choose **Run Immediately** →
**New Blank Automation**. Add these actions in order:

1. **Find Health Samples** → Type **Resting Heart Rate** → add filter
   **Start Date is in the last 1 day** → Sort by **Start Date**, **Latest First** →
   **Limit** on, **1**.
2. **Find Health Samples** → same settings, Type **Heart Rate Variability**.
3. **Find Health Samples** → same settings, Type **Respiratory Rate**.
4. **Find Health Samples** → same settings, Type **Blood Oxygen Saturation**
   (it may be called **Oxygen Saturation**).
5. **Find Health Samples** → Type **Sleep Analysis**, filter **Start Date is in the
   last 1 day**, add a second filter **Value is not In Bed**, a third
   **Value is not Awake**. No limit.
6. **Get Details of Health Samples** → **Duration** (from step 5's samples).
7. **Calculate Statistics** → **Sum** (of step 6).
8. **Text** — type this, and for each `[ ]` tap the variable from that step
   (for steps 1–4, tap the variable once more and choose **Value**):

   ```
   {"type":"health","resting_heart_rate":[step 1],"hrv":[step 2],"respiratory_rate":[step 3],"blood_oxygen":[step 4],"sleep_hours":[step 7]}
   ```

9. **Add New Event** → Title `JARVIS Health`, Calendar **JARVIS Health**,
   **Notes**: the **Text** from step 8. Turn **Show Compose Sheet** off.

Tap **Done**. To test it straight away, open the automation and tap the play button.
Within 15 minutes, ask JARVIS **"what does my watch say"**.

## What JARVIS does with it

- **"How am I doing physically"** compares today with your own last 30 days.
  He needs a week of readings before he knows your normal.
- When something is clearly off — a short night, a resting heart rate well above
  your usual, a low heart rate variability, a raised breathing rate, low blood
  oxygen, or several nights up past 1 AM — the morning brief says what he noticed
  and asks what's going on. On a normal day he says nothing about it.
- He never diagnoses anything. The readings stay on your PC.
