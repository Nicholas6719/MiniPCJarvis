#!/bin/bash
# Sign the JARVIS Health Shortcut and add it to Shortcuts on this Mac.
# iCloud then syncs it to the iPhone. Run on the Mac, from anywhere:
#
#   bash install_on_mac.sh
#
# What it does, and nothing else:
#   1. fetches apple/JARVIS Health.shortcut (unsigned) from the JARVIS repo on GitHub,
#      unless a copy sits next to this script
#   2. signs it with Apple's own tool:  shortcuts sign --mode anyone
#   3. checks the signed file really is signed (Apple's AEA1 header)
#   4. opens it in Shortcuts, which shows the "Add Shortcut" sheet
# No passwords, no accounts, no settings changed. Leaves the files in ~/Desktop/JARVIS-setup.
set -euo pipefail

NAME="JARVIS Health"
REPO_RAW="https://raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple"
WORK="$HOME/Desktop/JARVIS-setup"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say() { printf '\n==> %s\n' "$*"; }
die() { printf '\nSTOPPED: %s\n' "$*" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || die "this has to run on the Mac."
command -v shortcuts >/dev/null || die "the 'shortcuts' command is missing (needs macOS 12 or later)."

mkdir -p "$WORK"
UNSIGNED="$WORK/unsigned/$NAME.shortcut"
SIGNED="$WORK/$NAME.shortcut"
mkdir -p "$WORK/unsigned"

if [ -f "$HERE/$NAME.shortcut" ]; then
  say "Using the copy next to this script."
  cp "$HERE/$NAME.shortcut" "$UNSIGNED"
else
  say "Downloading the unsigned Shortcut from the JARVIS repo."
  curl -fsSL "$REPO_RAW/${NAME// /%20}.shortcut" -o "$UNSIGNED" || die "could not download it - check the internet connection."
fi

plutil -lint "$UNSIGNED" >/dev/null || die "the downloaded file is not a valid Shortcut file."
grep -q "is.workflow.actions.filter.health.quantity" "$UNSIGNED" || die "that is not the JARVIS Health Shortcut."

say "Signing it with Apple's tool (this sends a copy to Apple to sign; it contains no personal data)."
rm -f "$SIGNED"
if ! shortcuts sign --mode anyone --input "$UNSIGNED" --output "$SIGNED" 2>"$WORK/sign.log"; then
  # Apple's tool sometimes refuses the XML form; the binary form of the same file works.
  say "Retrying with the binary form of the same file."
  cp "$UNSIGNED" "$WORK/unsigned/binary.shortcut"
  plutil -convert binary1 "$WORK/unsigned/binary.shortcut"
  mv "$WORK/unsigned/binary.shortcut" "$WORK/unsigned/$NAME.shortcut"
  shortcuts sign --mode anyone --input "$WORK/unsigned/$NAME.shortcut" --output "$SIGNED" 2>>"$WORK/sign.log" \
    || die "signing failed: $(tail -3 "$WORK/sign.log"). Is this Mac signed in to iCloud (System Settings > your name)?"
fi

[ -s "$SIGNED" ] || die "signing produced no file: $(tail -3 "$WORK/sign.log")"
MAGIC="$(head -c 4 "$SIGNED")"
if [ "$MAGIC" = "AEA1" ]; then
  say "Signed: $SIGNED ($(wc -c <"$SIGNED" | tr -d ' ') bytes)."
else
  # Not fatal by itself: the import below is the real test.
  say "Warning: the signed file has no AEA1 header (got '$MAGIC'); trying the import anyway. See $WORK/sign.log"
fi

if shortcuts list 2>/dev/null | grep -qx "$NAME"; then
  say "A Shortcut named \"$NAME\" is already in your library. Delete it in the Shortcuts app first,"
  say "then run this script again (Shortcuts silently skips a second copy with the same name)."
  exit 2
fi

say "Opening it in Shortcuts - click \"Add Shortcut\"."
open "$SIGNED"
for _ in $(seq 1 60); do
  sleep 2
  if shortcuts list 2>/dev/null | grep -qx "$NAME"; then
    say "DONE: \"$NAME\" is in your Shortcuts library. iCloud will put it on the iPhone within a minute."
    exit 0
  fi
done
say "Waiting for \"Add Shortcut\" timed out. If you clicked it, check: shortcuts list | grep JARVIS"
exit 3
