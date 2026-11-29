"""Builds the two Streamer.bot TTS actions (Tts.cs + TtsMod.cs) for GreMi's PC.

python3 tts.py <reward ids file> <out.json> [actions.json]
The reward ids file is 'rewards-sync' output ("<id> | TTS Message | ..."). Writes a JSON
list of the two actions; with actions.json it also checks they splice into it cleanly.
install_tts.ps1 (project files) splices them into data/actions.json with Streamer.bot closed.
"""
import json
import pathlib
import sys
import uuid

from apply import code, reward_ids

TITLE = "TTS Message"
ALERT_Q = "173e3f8d-1fd4-4a7d-8c4c-df18153588f5"   # GreMi's blocking "Alert Q"
TWITCH = {"sub": 103, "resub": 104, "gift": 105, "giftbomb": 106, "reward": 112, "chat": 133}


def trig(kind, **extra):
    return dict(extra, id=str(uuid.uuid4()), type=TWITCH[kind], enabled=True, exclusions=[])


def action(name, queue, triggers, subs):
    return {"id": str(uuid.uuid4()), "queue": queue, "enabled": True, "excludeFromHistory": False,
            "excludeFromPending": False, "name": name, "group": "TTS", "alwaysRun": False,
            "randomAction": False, "concurrent": name != "TTS", "triggers": triggers, "subActions": subs}


def build(reward_id):
    return [
        action("TTS", ALERT_Q, [trig("reward", rewardId=reward_id), trig("sub", tiers=16),
                                trig("resub", tiers=16, min=1, max=-1),
                                trig("gift", tiers=16, min=-1, max=-1, subType=0, monthsGifted=15),
                                trig("giftbomb", tiers=16, min=1, max=-1, subType=0)],
               [code("Tts.cs", label="TTS")]),
        action("TTS Mod Controls", "00000000-0000-0000-0000-000000000000", [trig("chat")],
               [code("TtsMod.cs", label="TTS mod controls")]),
    ]


def main(ids_file, out, actions=None):
    import apply
    apply.REWARDS = [TITLE]
    rid = reward_ids(pathlib.Path(ids_file).read_text())[TITLE]
    new = build(rid)
    pathlib.Path(out).write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":")))
    if actions:
        text = pathlib.Path(actions).read_bytes().decode("utf-8-sig").rstrip()
        assert text.endswith("]}") and '"group":"TTS"' not in text
        data = json.loads(text[:-2] + "," + pathlib.Path(out).read_text()[1:-1] + "]}")
        assert [a["name"] for a in data["actions"][-2:]] == ["TTS", "TTS Mod Controls"]
        print(f"splices cleanly: {len(data['actions'])} actions")
    print(f"wrote {out} (reward {rid})")


if __name__ == "__main__":
    main(*sys.argv[1:4])
