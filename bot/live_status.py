"""Keeps the 🔴┃STATUS voice channel in the STATS category in step with GreMi's Twitch stream.

stats.yml used to be the only thing renaming it, but GitHub fires that schedule only every few
hours, so a whole stream could pass with the channel still on OFFLINE. socials_live checks Twitch
every 30 s anyway and hands each reading to update() here.

Discord allows 2 channel renames per 10 minutes, so a new state must be seen twice in a row
(about a minute) and renames are at least RENAME_GAP apart. stats.yml still renames it too, as a
backup when the bot is down; both read the same Twitch answer, so they never fight.
"""

import asyncio
import logging
import time

EMOJI = "\U0001F534"
RENAME_GAP = 300   # seconds between renames (Discord: 2 per 10 minutes per channel)
CONFIRM = 2        # same reading this many times in a row before renaming
EDIT_TIMEOUT = 30  # give up on a rename that hangs (discord.py waits out rate limits)

log = logging.getLogger("race_control.live_status")


def bold_caps(text):
    """Same lettering as update_stats.bold_caps (maths sans-serif bold)."""
    out = []
    for ch in text.upper():
        if "A" <= ch <= "Z":
            out.append(chr(0x1D5D4 + ord(ch) - ord("A")))
        elif "0" <= ch <= "9":
            out.append(chr(0x1D7EC + ord(ch) - ord("0")))
        else:
            out.append(ch)
    return "".join(out)


def wanted_name(live):
    return f"{EMOJI}┃{bold_caps('status: live now' if live else 'status: offline')}"


def find_channel(guild):
    """The 🔴 voice channel inside the STATS category, or None."""
    marker = bold_caps("stats")
    for ch in getattr(guild, "voice_channels", []):
        cat = getattr(ch, "category", None)
        if ch.name.startswith(EMOJI + "┃") and cat is not None and marker in cat.name:
            return ch
    return None


class Switch:
    """Decides when to rename: debounced readings, renames spaced RENAME_GAP apart."""

    def __init__(self):
        self.last = None      # last reading (True/False)
        self.streak = 0       # how many times in a row it was seen
        self.renamed_at = 0.0

    def decide(self, live, current_name, now):
        """The new channel name, or None to leave it."""
        if live is None:
            return None
        self.streak = self.streak + 1 if live == self.last else 1
        self.last = live
        name = wanted_name(live)
        if current_name == name or self.streak < CONFIRM:
            return None
        if now - self.renamed_at < RENAME_GAP:
            return None
        return name


SWITCH = Switch()


async def update(guild, live, report=None):
    """Called by socials_live after each Twitch check; live is True/False (None = unknown).
    Never raises."""
    try:
        ch = find_channel(guild) if guild else None
        if ch is None:
            return
        now = time.time()
        name = SWITCH.decide(live, ch.name, now)
        if not name:
            return
        SWITCH.renamed_at = now
        await asyncio.wait_for(ch.edit(name=name, reason="Twitch live status"), EDIT_TIMEOUT)
        log.info("status channel -> %s", "live" if live else "offline")
    except Exception as e:
        log.warning("status channel rename failed: %s", e)
        if report:
            await report(f"status channel: rename failed ({e})")
