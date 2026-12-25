# Brief for Claude on Nicholas's MacBook: set up the JARVIS watch feed

You are a Claude Code session on Nicholas's MacBook. JARVIS (his assistant) runs
on his Windows PC; it is already built, tested and waiting. Your job is to get
his Apple Watch readings flowing to it. Work through the steps in order, say in
one line what you are doing at each, and stop and tell him if anything differs
from what is described here.

How it works, so you can reason about problems: an iPhone Shortcut named
**JARVIS Health** runs every time he opens Messages (Health data can only be
read while the phone is unlocked). It writes his readings into hidden events in
his default iCloud calendar, dated ten years in the past. JARVIS reads them over
CalDAV every five minutes and deletes them. JARVIS needs an Apple
**app-specific password** to read his calendar.

## Ground rules

- **Never type, paste, read aloud or store any password, passcode or code.** That
  includes his Apple ID password and the new app-specific password. He does
  those himself. If a screen asks for one, hand it to him.
- Change nothing on the Mac or the phone beyond what is listed here. Do not
  delete any Shortcut. If one named "JARVIS Health" already exists, ask him
  before anything else.
- Browsers are view-only for you. To open a web page, run `open "<url>"` and
  let him click.
- If you have computer use, the Shortcuts app is fully usable. iPhone Mirroring
  is optional: use it only if it is already set up and opens without asking you
  for a passcode.

## Step 1: check the Mac (you, about 1 minute)

```bash
sw_vers -productVersion        # needs 12 or later; 14+ if you are using computer use
shortcuts list | head -3       # the Shortcuts command works
shortcuts list | grep -x "JARVIS Health" && echo "ALREADY THERE - ask him first"
```

He must be signed in to iCloud on this Mac (System Settings → his name), with
**Shortcuts** syncing over iCloud (Shortcuts → Settings → "Sync with iCloud",
which is on by default). If it isn't on, ask him to turn it on.

## Step 2: sign and install the Shortcut (you, about 2 minutes)

```bash
curl -fsSL "https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple/install_on_mac.sh" -o /tmp/install_on_mac.sh
cat /tmp/install_on_mac.sh     # read it before running it
bash /tmp/install_on_mac.sh
```

The script downloads the unsigned Shortcut from his repository, signs it with
Apple's own `shortcuts sign --mode anyone`, checks that it is signed, and opens it
in Shortcuts. **Click "Add Shortcut"** in the sheet that appears, or ask him to.
It is finished when the script prints `DONE`. Exit code 2 means a Shortcut with
that name already exists (ask him). Any other failure prints `STOPPED:` with the
reason. The usual one is that the Mac is not signed in to iCloud.

Optional check (computer use): open the Shortcut in the Shortcuts app and take a
screenshot. You should see Find Health Samples actions with types Heart Rate,
Resting Heart Rate, Steps and Active Calories near the top. Health actions cannot
run on a Mac, so don't press play here.

## Step 3: the new app-specific password (him, about 1 minute)

Run `open "https://account.apple.com/account/manage/section/security"` and tell
him:

> Sign in, then click **App-Specific Passwords**, then **+**. Name it **JARVIS** and
> click Create. Copy the code Apple shows (four groups of four letters). Paste it
> into your **Telegram chat with JARVIS** as its own message. JARVIS checks it with
> Apple, deletes your message, and replies "Connected to iCloud".

If JARVIS asks which email to use, he sends the email he signs in to iCloud with.
If JARVIS says Apple refused it, the cause is nearly always that he pasted his
normal password instead of the new code: make another code and paste that.

## Step 4: on his iPhone (him, or you via iPhone Mirroring, about 2 minutes)

Wait about a minute for iCloud to bring the Shortcut to the phone, then:

1. **Run it once by hand.** Open the Shortcuts app, tap **JARVIS Health**. iOS asks
   for permissions one after another. Tap **Allow** each time, and on the Health
   screen tap **Turn On All**, then **Allow**. It may also ask about Calendar and
   Files. Allow both. Running it by hand also sends the first readings.
2. **Count only the watch.** Shortcuts adds up every source that recorded the same
   steps and calories (35,632 steps sent for a day the Health app calls 19,761; 834
   calories against 475). In JARVIS Health, find the two Find Health Samples actions
   whose Types are **Steps** and **Active Calories**, and to each add the filter
   **Source** *is* his Apple Watch, matching **All** filters. The watch's name is personal to
   him, so the file can't carry it: this is redone after every reinstall.
3. **Make it automatic.** In the Shortcuts app, go to **Automation → + (top
   right) → App**, then:
   - choose **Messages**
   - tick **Is Opened** (only that one)
   - choose **Run Immediately**
   - turn **off** "Notify When Run"
   - tap **Next**, pick **JARVIS Health**, then **Done**.

That's the whole phone part. From now on, every time he opens Messages, JARVIS
gets fresh readings.

## Step 5: confirm (wait up to 10 minutes)

Within about five minutes of the hand-run in step 4, JARVIS sends a Telegram
message starting **"Your watch is connected, sir."** with his current heart rate,
resting heart rate, steps and calories. That message is the proof. A second
message, about fifteen minutes later, lists the once-a-day readings (heart rate
variability, last night's sleep, breathing, blood oxygen) and names any that did
**not** come through.

## If something does not come through

| What he sees | What it means | What to do |
|---|---|---|
| No "connected" message after 10 minutes | JARVIS can't see the events | Check that step 3 got "Connected to iCloud". On the iPhone, check **Settings → Apps → Calendar → Default Calendar** is an **iCloud** calendar (not "On My iPhone" or Gmail). Then open Messages again. |
| A Shortcut error mentioning a Health type when it runs by hand | iOS uses a different name for that type | Tell Nicholas the exact message. Claude on the PC fixes it with one setting in `apple/make_shortcut.py`. Then delete the Shortcut and repeat step 2. |
| "Not coming through yet: blood oxygen" for several days | His watch may not measure it, or its type name differs | From this Mac: `curl -fsSL https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple/make_shortcut.py -o /tmp/make_shortcut.py && python3 /tmp/make_shortcut.py --spo2-label "Blood Oxygen" --out "/tmp/JARVIS Health.shortcut"`. Then ask him to delete the old Shortcut in the Shortcuts app and run `bash /tmp/install_on_mac.sh` (it uses the new file because it sits in the same folder). Last, redo step 4 on the phone: run it once by hand, and point the Messages automation at the new Shortcut. |
| "Not coming through yet: sleep" | No watch overnight | Nothing to fix. It comes back on nights he wears it. |
| A "no samples found" alert once in a morning | Same: no sleep data that night | Nothing to fix. It can't repeat that day. |

When it's done, tell him in two or three plain sentences what was set up and
that the "connected" message is how he knows it works.
