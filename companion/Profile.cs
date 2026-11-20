using System;
using System.IO;
using HarmonyLib;
using UnityEngine;
using VRoid.Studio.StartScreen;

namespace VroidLiteCodexCompanion;
internal static class Profile
{
    internal static string Home;
    internal static void Install(string[] args)
    {
        int i = Array.IndexOf(args, "-vroidLiteCodexHome");
        Home = i >= 0 && i + 1 < args.Length ? args[i + 1] : Path.GetFullPath(Path.Combine(BepInEx.Paths.BepInExRootPath, "..", "profile"));
        Directory.CreateDirectory(Home);
        var h = new Harmony("local.vroidlitecodex.profile");
        h.Patch(AccessTools.PropertyGetter(typeof(ModelFileAccessHistory), "SaveJsonPath"), prefix: new HarmonyMethod(typeof(Profile), nameof(Recent)));
        var getter = AccessTools.PropertyGetter(typeof(Application), "persistentDataPath");
        h.Patch(getter, prefix: new HarmonyMethod(typeof(Profile), nameof(DataPath)));
        if (!string.Equals(Path.GetFullPath(Application.persistentDataPath), Path.GetFullPath(Home), StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Could not activate the independent Studio profile");
    }

    static bool Recent(ref string __result)
    {
        __result = Path.Combine(Home, "file_access_history.json");
        return false;
    }

    static bool DataPath(ref string __result)
    {
        __result = Home;
        return false;
    }
}
