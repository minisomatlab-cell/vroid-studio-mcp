using System;
using System.Collections.Generic;
using System.Reflection;
using System.Text.Json;
using HarmonyLib;
using Il2CppInterop.Runtime.InteropTypes.Arrays;
using Option = VRoid.Studio.ModelPresetsSelector.IOptionViewModel;
using Collection = Il2CppSystem.Collections.Generic.IReadOnlyCollection<VRoid.Studio.ModelPresetsSelector.IOptionViewModel>;
using VRoid.Studio.Dialog.ViewModel;
using VRoid.Studio.ModelPresetsSelector;

namespace VroidMcp.ExportControls;

internal static class CustomLibrary
{
    private static int? templateIndex;
    private static string templateResult;

    // Studio 2.16 exposes CustomItemOptions as IReadOnlyCollection, backed by a
    // native Option[]. The v1.1.0 upstream generic reader returns zero entries
    // even when Count is two (the Add and Import tiles). Use the typed array
    // for this collection; all other upstream collection readers run normally.
    internal static void Install()
    {
        var original = typeof(VroidStudioMcp.Interop).GetMethod("EnumerateList");
        var prefix = typeof(CustomLibrary).GetMethod(nameof(ReadOptions), BindingFlags.Static | BindingFlags.NonPublic);
        var hooks = new Harmony("local.vroidmcp.customoptions");
        hooks.Patch(original, prefix: new HarmonyMethod(prefix));
        var show = typeof(DialogProviderViewModel).GetMethod("Show", new[] { typeof(DialogViewModelBase) });
        var answer = typeof(CustomLibrary).GetMethod(nameof(ChooseTemplate), BindingFlags.Static | BindingFlags.NonPublic);
        hooks.Patch(show, postfix: new HarmonyMethod(answer));
    }

    private static bool ReadOptions(object o, ref List<object> __result)
    {
        if (o is not Collection collection || VroidStudioMcp.Interop.TypeName(o) != typeof(Option).FullName + "[]")
            return true;
        var array = new Il2CppReferenceArray<Option>(collection.Pointer);
        var items = new List<object>(array.Length);
        for (int i = 0; i < array.Length; i++) items.Add(array[i]);
        __result = items;
        return false;
    }

    internal static string BeginTemplate(int index)
    {
        if (index < 0) throw new ArgumentOutOfRangeException(nameof(index));
        templateIndex = index;
        templateResult = null;
        return "ready";
    }

    internal static string EndTemplate()
    {
        templateIndex = null;
        return templateResult ?? "{}";
    }

    // Some clothing slots open a second native dialog asking for a base mesh.
    // Answer only that dialog during this create request, through its own Select().
    private static void ChooseTemplate(DialogProviderViewModel __instance, DialogViewModelBase __0)
    {
        if (!templateIndex.HasValue || __0 == null) return;
        var dialog = __0.TryCast<AddClothingCustomItemDialogViewModel>();
        if (dialog == null) return;
        int index = templateIndex.Value;
        templateIndex = null;
        var names = new List<string>();
        try
        {
            var categories = dialog._categories;
            for (int i = 0; i < categories.Count; i++)
            {
                var category = categories[i];
                if (category.TransferableGroupType != dialog._targetTransferableGroupType) continue;
                var options = category._presets;
                for (int j = 0; j < options.Length; j++) names.Add(options[j].TranslatedTemplateName ?? options[j].TranslatedDisplayName);
                if (index >= options.Length) break;
                options[index].Select();
                templateResult = JsonSerializer.Serialize(new { selected = true, index, name = names[index], count = names.Count });
                return;
            }
            templateResult = JsonSerializer.Serialize(new { selected = false, index, options = names });
        }
        catch (Exception e)
        {
            templateResult = JsonSerializer.Serialize(new { selected = false, index, error = e.Message });
        }
        __instance.Dismiss();
    }
}
