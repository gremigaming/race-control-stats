using System;
using System.Collections.Generic;
using System.Linq;

// Streamer.bot action "TTS Mod Controls" (group TTS, default queue so it works while TTS talks).
// Trigger: Twitch Chat Message. Mods and GreMi only:
//   !skip                 stop the TTS line being read now
//   !tts off / !tts on    mute or unmute all TTS (resets to on when Streamer.bot restarts)
//   !tts ban <word>       add a word to the TTS filter (!tts unban <word> removes it)
//   !tts voice <name>     pick a Windows voice by (part of) its name, e.g. "david" or "zira"; "!tts voice" = default English
public class CPHInline
{
    public bool Execute()
    {
        string msg = (Arg("rawInput") != "" ? Arg("rawInput") : Arg("message")).Trim();
        string low = msg.ToLowerInvariant();
        if (!low.StartsWith("!skip") && !low.StartsWith("!tts")) return true;
        bool mod = Arg("isModerator").ToLowerInvariant() == "true" || Arg("isBroadcaster").ToLowerInvariant() == "true"
                   || Arg("userName").ToLowerInvariant() == Arg("broadcastUserName").ToLowerInvariant();
        if (!mod) return true;

        string[] parts = msg.Split(new[] { ' ' }, 3, StringSplitOptions.RemoveEmptyEntries);
        string cmd = parts[0].ToLowerInvariant();
        string sub = parts.Length > 1 ? parts[1].ToLowerInvariant() : "";
        string rest = parts.Length > 2 ? parts[2].Trim() : "";

        if (cmd == "!skip" || (cmd == "!tts" && sub == "skip"))
        {
            CPH.SetGlobalVar("ttsSkip", true, false);
            CPH.StopSoundPlayback("gremi_tts");
            return true;
        }
        if (cmd != "!tts") return true;
        if (sub == "off")
        {
            CPH.SetGlobalVar("ttsMuted", true, false);
            CPH.SetGlobalVar("ttsSkip", true, false);
            CPH.StopSoundPlayback("gremi_tts");
            CPH.SendMessage("🔇 TTS muted. !tts on to turn it back on.");
        }
        else if (sub == "on")
        {
            CPH.SetGlobalVar("ttsMuted", false, false);
            CPH.SendMessage("🔊 TTS is back on.");
        }
        else if ((sub == "ban" || sub == "unban") && rest != "")
        {
            var words = (CPH.GetGlobalVar<string>("ttsBannedWords", true) ?? "")
                .Split(',').Select(w => w.Trim().ToLowerInvariant()).Where(w => w != "").ToList();
            string w2 = rest.ToLowerInvariant().Replace(",", " ").Trim();
            words.Remove(w2);
            if (sub == "ban") words.Add(w2);
            CPH.SetGlobalVar("ttsBannedWords", string.Join(",", words), true);
            CPH.SendMessage(sub == "ban" ? "TTS filter: added that word." : "TTS filter: removed that word.");
        }
        else if (sub == "voice")
        {
            CPH.SetGlobalVar("ttsVoice", rest.Replace("'", ""), true);
            CPH.SendMessage(rest == "" ? "TTS voice: default English voice." : "TTS voice set to the first Windows voice matching \"" + rest + "\".");
        }
        else
        {
            CPH.SendMessage("TTS: !skip, !tts off, !tts on, !tts ban <word>, !tts unban <word>, !tts voice <name>");
        }
        return true;
    }

    string Arg(string key)
    {
        return args.ContainsKey(key) && args[key] != null ? args[key].ToString() : "";
    }
}
