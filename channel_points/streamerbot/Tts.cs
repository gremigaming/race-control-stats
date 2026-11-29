using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;

// Streamer.bot action "TTS" (group TTS, queue "Alert Q" so it never talks over an alert or itself).
// Triggers: the "TTS Message" reward (bot/channel_rewards.json), Twitch Sub, Resub, Gift Sub, Gift Bomb.
// Windows voices through PowerShell, no extra app. Mods control it with the "TTS Mod Controls"
// action (TtsMod.cs): !skip, !tts off/on, !tts ban/unban <word>, !tts voice <name>.
public class CPHInline
{
    const int MAX = 150;
    const float VOLUME = 0.8f;
    const string SOUND = "gremi_tts";

    public bool Execute()
    {
        string kind = Kind();
        string user = Name(Arg("user") != "" ? Arg("user") : Arg("userName"));
        string line;
        if (kind == "reward")
        {
            string text = Clean(Arg("rawInput"));
            if (text == null)
            {
                CPH.SendMessage("@" + Arg("user") + " your TTS message was blocked (max " + MAX + " characters, no links or bad words).");
                return true;
            }
            if (Muted())
            {
                CPH.SendMessage("@" + Arg("user") + " TTS is muted for a moment, sorry!");
                return true;
            }
            line = user + " says: " + text;
        }
        else
        {
            if (Muted()) return true;
            bool anon = Arg("anonymous").ToLowerInvariant() == "true";
            string from = anon ? "An anonymous viewer" : user;
            string msg = SubMessage();
            if (kind == "giftbomb")
                line = from + " just gifted " + Num("gifts", 1) + " subs! Thank you!";
            else if (kind == "gift")
                line = from + " gifted a sub to " + Name(Arg("recipientUser")) + "!";
            else if (kind == "resub")
                line = user + " resubscribed for " + Num("cumulative", 2) + " months! " + msg;
            else
                line = user + " just subscribed! " + msg;
            CPH.Wait(1000);   // let the alert sound breathe first
        }
        Speak(line.Trim());
        return true;
    }

    string Arg(string key)
    {
        return args.ContainsKey(key) && args[key] != null ? args[key].ToString() : "";
    }

    int Num(string key, int fallback)
    {
        int n;
        return int.TryParse(Arg(key), out n) && n > 0 ? n : fallback;
    }

    string Kind()
    {
        string src = Arg("__source");
        if (src == "TwitchRewardRedemption" || Arg("rewardId") != "") return "reward";
        if (src == "TwitchGiftBomb" || (src == "" && Arg("gifts") != "")) return "giftbomb";
        if (src == "TwitchGiftSub" || (src == "" && Arg("recipientUser") != "")) return "gift";
        if (src == "TwitchReSub" || (src == "" && Num("cumulative", 1) > 1)) return "resub";
        return "sub";
    }

    bool Muted()
    {
        return CPH.GetGlobalVar<bool>("ttsMuted", false);
    }

    // Sub/resub messages are shortened instead of dropped; a message that fails the filter is left out.
    string SubMessage()
    {
        string raw = Arg("messageStripped") != "" ? Arg("messageStripped") : Arg("rawInput");
        raw = Regex.Replace(raw, @"\s+", " ").Trim();
        if (raw.Length > MAX)
        {
            raw = raw.Substring(0, MAX);
            int cut = raw.LastIndexOf(' ');
            if (cut > 80) raw = raw.Substring(0, cut);
        }
        return Clean(raw) ?? "";
    }

    // Names are read as typed, unless they hit the word filter.
    string Name(string name)
    {
        string n = Regex.Replace(name, @"[_\-]+", " ").Trim();
        return n == "" || Bad(n) ? "Someone" : n;
    }

    // null = blocked. Max 150 characters, no links, no bad words; strips emoji, zalgo and long letter spam.
    string Clean(string text)
    {
        text = Regex.Replace(text ?? "", @"\s+", " ").Trim();
        if (text.Length == 0 || text.Length > MAX) return null;
        string low = text.ToLowerInvariant();
        if (Regex.IsMatch(low, @"(https?:|www\.|\b[a-z0-9-]+\.(com|net|org|gg|tv|ly|io|nl|be|de|co|me|xyz|app)\b)")) return null;
        if (Bad(text)) return null;
        text = Regex.Replace(text, @"[^\p{L}\p{N}\s\.,!\?'\-:;()&%€\$]", "");
        text = Regex.Replace(text, @"(\p{L})\1{3,}", "$1$1$1");
        text = Regex.Replace(text, @"([!\?\.])\1{2,}", "$1$1");
        text = Regex.Replace(text, @"\s+", " ").Trim();
        return text.Length == 0 ? null : text;
    }

    // Anywhere in the text (also with spaces/dots between letters or 1/3/4 for i/e/a).
    static readonly string[] ANYWHERE = { "nigg", "nigga", "faggot", "retard", "kanker", "hitler", "kys", "killyourself" };
    // Only as whole words, so steering/grapes/catering stay fine.
    static readonly string[] WORDS = { "fag", "fags", "cunt", "cunts", "rape", "raped", "rapist", "nazi", "nazis",
                                       "heil", "tering", "tyfus", "pedo", "kill yourself", "kill urself", "neck yourself" };

    bool Bad(string text)
    {
        string low = text.ToLowerInvariant();
        string leet = low.Replace('1', 'i').Replace('!', 'i').Replace('3', 'e').Replace('4', 'a').Replace('@', 'a')
                         .Replace('0', 'o').Replace('5', 's').Replace('$', 's');
        string squashed = Regex.Replace(leet, @"[^\p{L}]", "");
        foreach (string b in ANYWHERE)
            if (b.Length > 3 ? squashed.Contains(b) : Regex.IsMatch(leet, @"\b" + b + @"\b")) return true;
        var words = new List<string>(WORDS);
        string extra = CPH.GetGlobalVar<string>("ttsBannedWords", true) ?? "";
        foreach (string w in extra.Split(','))
            if (w.Trim() != "") words.Add(w.Trim().ToLowerInvariant());
        foreach (string w in words)
            if (Regex.IsMatch(leet, @"(^|[^\p{L}])" + Regex.Escape(w) + @"($|[^\p{L}])")) return true;
        return false;
    }

    // Windows speech to a wav (PowerShell, text passed through a file so nothing typed in chat can run),
    // then played as a named Streamer.bot sound so !skip can stop it.
    void Speak(string line)
    {
        string dir = Path.Combine(Path.GetTempPath(), "gremi_tts");
        string id = Guid.NewGuid().ToString("N");
        string txt = Path.Combine(dir, id + ".txt"), wav = Path.Combine(dir, id + ".wav");
        try
        {
            Directory.CreateDirectory(dir);
            File.WriteAllText(txt, line, new UTF8Encoding(false));
            string voice = (CPH.GetGlobalVar<string>("ttsVoice", true) ?? "").Replace("'", "");
            string ps =
                "Add-Type -AssemblyName System.Speech;" +
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;" +
                "$v = @($s.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo });" +
                "$p = $v | Where-Object { $_.Name -like '*" + voice + "*' -and '" + voice + "' -ne '' } | Select-Object -First 1;" +
                "if (-not $p) { $p = $v | Where-Object { $_.Culture.Name -like 'en-*' } | Select-Object -First 1 };" +
                "if ($p) { $s.SelectVoice($p.Name) };" +
                "$s.SetOutputToWaveFile('" + wav + "');" +
                "$s.Speak([IO.File]::ReadAllText('" + txt + "', [Text.Encoding]::UTF8));" +
                "$s.Dispose()";
            string encoded = Convert.ToBase64String(Encoding.Unicode.GetBytes(ps));
            CPH.SetGlobalVar("ttsSkip", false, false);
            var p = Process.Start(new ProcessStartInfo("powershell.exe",
                "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + encoded)
                { CreateNoWindow = true, UseShellExecute = false });
            if (p == null) return;
            if (!p.WaitForExit(20000))
            {
                try { p.Kill(); } catch { }
                CPH.LogWarn("[TTS] speech took too long: " + line);
                return;
            }
            if (!File.Exists(wav) || CPH.GetGlobalVar<bool>("ttsSkip", false)) return;
            CPH.LogInfo("[TTS] " + line);
            CPH.PlaySound(wav, VOLUME, true, SOUND, false);
        }
        catch (Exception e)
        {
            CPH.LogWarn("[TTS] speech failed: " + e.Message);
        }
        finally
        {
            try { File.Delete(txt); } catch { }
            try { File.Delete(wav); } catch { }
        }
    }
}
