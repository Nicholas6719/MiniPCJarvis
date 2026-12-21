# Watch setup, done for him: Claude on the MacBook, with computer use and iPhone Mirroring

**Nicholas: to start, open the Claude desktop app on your MacBook, go to the Code tab,
turn on computer use, and paste this one line:**

> Read https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple/MAC_COMPUTER_USE_SETUP.md and do what it says. Ask me only when it tells you to.

Keep your iPhone **locked, nearby, with Bluetooth and Wi-Fi on**. iPhone Mirroring
only connects to a locked phone. Stay within earshot: Claude will stop twice for
things only you can do (your Apple password, and one iCloud code). Everything else
is Claude's.

---

## For Claude: your job

You are Claude on Nicholas's MacBook, with a shell and **computer use**. JARVIS, his
assistant, runs on his Windows PC and is waiting for his Apple Watch readings.
Your job: install the **JARVIS Health** Shortcut, give it its permissions on his
iPhone through **iPhone Mirroring**, and create the automation that runs it.
Then wait for JARVIS's confirmation on Telegram. You do the work. He is only asked
for the things marked **HIM** below.

The full reference brief, which covers how the feed works and what to do when
something fails, is `apple/MAC_SETUP_FOR_CLAUDE.md` in the same repository. Read
it first:

```bash
curl -fsSL "https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple/MAC_SETUP_FOR_CLAUDE.md"
```

### Rules that override everything else

- **Never type, paste, copy, read aloud or store a password, passcode, verification
  code or app-specific password**, on the Mac, the iPhone, a web page or in Telegram.
  When any screen asks for one, stop and say: "This one is yours: <what the screen
  wants>." Then wait.
- Never approve Face ID, Touch ID or a passcode prompt for him. Never press Allow on
  a **system** security prompt that asks to control the Mac. Tell him what it asks.
- Web pages go through the browser tools, never computer-use clicks in a browser
  (browsers are view-only to computer use).
- Change nothing else on either device. Delete nothing. If a Shortcut or automation
  named "JARVIS Health" already exists, stop and ask him.
- Say in one line what you are doing at each step. Take a screenshot before each
  click on the phone. Mirroring lags, so screenshot again after each tap before the
  next one.

### Step 1: the Mac (you)

```bash
sw_vers -productVersion     # iPhone Mirroring needs macOS 15 (Sequoia) or later
shortcuts list | grep -x "JARVIS Health" && echo "ALREADY THERE - ask him"
```

If macOS is older than 15, there is no iPhone Mirroring. Do steps 2 and 3 anyway,
then hand him step 4 of `MAC_SETUP_FOR_CLAUDE.md` to do on the phone himself.

### Step 2: sign and install the Shortcut (you)

```bash
curl -fsSL "https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple/install_on_mac.sh" -o /tmp/install_on_mac.sh
cat /tmp/install_on_mac.sh      # read it before you run it
bash /tmp/install_on_mac.sh
```

When the Shortcuts sheet opens on the Mac, click **Add Shortcut** yourself
(computer use, Shortcuts app). Done when the script prints `DONE`. iCloud then
carries the Shortcut to his iPhone, usually within a minute.

### Step 3: the app-specific password (HIM, with you guiding)

Open `https://account.apple.com/account/manage/section/security` in the browser and
say:

> "This one is yours. Sign in, click App-Specific Passwords, then +, name it JARVIS,
> and click Create. Copy the code it shows and paste it into your Telegram chat with
> JARVIS as its own message. Tell me when JARVIS replies 'Connected to iCloud'."

Do not touch that page while he is on it. Wait for him to tell you it's done.

### Step 4: on the iPhone, through iPhone Mirroring (you)

1. Open the **iPhone Mirroring** app. If it asks for the Mac's password or Touch ID,
   or for the iPhone's passcode, say "This one is yours" and wait. If it says the
   iPhone is in use or unlocked, ask him to lock it and put it down.
2. On the mirrored phone, open **Shortcuts**. Wait until **JARVIS Health** appears
   in All Shortcuts. If it hasn't appeared after two minutes, pull down to refresh
   once, then ask him whether Shortcuts on the phone is signed in to the same iCloud.
3. **Run it once.** Tap **JARVIS Health**. iOS asks for permissions one at a time:
   - Health: tap **Turn On All**, then **Allow**.
   - Calendar, and Files or iCloud Drive: **Allow** (or "Always Allow").
   - "Allow JARVIS Health to share…" / "Allow … to access …": **Allow**.

   These are the Shortcut's own data permissions, and he asked for them: approving
   them is your job. Anything that asks for **Face ID or a passcode** is his. If a
   prompt never appears in the mirrored view, or a tap does nothing, say which
   prompt it is and ask him to tap it on the phone itself. iOS keeps some
   confirmations off the mirror.
4. **Make it automatic.** In Shortcuts: the **Automation** tab, then **+** (or "New
   Automation"), then **App**. Choose **Messages**, tick **Is Opened** only, and
   choose **Run Immediately** (not "Run After Confirmation"). Turn **off** "Notify
   When Run". Tap **Next**, choose **JARVIS Health**, then **Done**.
5. Screenshot the finished automation and show it to him.

### Step 5: confirm (wait up to 10 minutes)

JARVIS sends him a Telegram message starting **"Your watch is connected, sir."**
within about five minutes of the run in step 4.3. That message is the proof. You
can't see Telegram, so ask him whether it arrived. If it hasn't come after 10
minutes, use the troubleshooting table in `MAC_SETUP_FOR_CLAUDE.md`. The usual
cause is the iPhone's **default calendar** not being an iCloud calendar
(Settings → Apps → Calendar → Default Calendar). You can check and change that
through the mirror.

When it's done, tell him in two or three plain sentences what was set up, and that
from now on every time he opens Messages, JARVIS gets fresh readings.
