using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using VRoid.Studio.ModelPresetsSelector;
using VRoid.Studio.EditRootScreen;
using VroidStudioMcp;

namespace VroidLiteCodexCompanion;
internal static class Sliders
{
    static BasePresetsSelectorViewModel Selector(string section, bool enter)
    {
        var edit = LiteHooks.ActiveEditRoot;
        var mode = section switch
        {
            "Face" => EditMode.FaceEditor,
            "Hairstyle" => EditMode.HairEditor,
            "Body" => EditMode.BodyEditor,
            "Outfit" => EditMode.ClothingEditor,
            _ => throw new ArgumentException(section)};
        if (enter && edit.EditMode != mode)
            edit.EditMode = mode;
        return section switch
        {
            "Face" => edit.FaceEditor.PresetsSelector,
            "Hairstyle" => edit.HairEditor.PresetsSelector,
            "Body" => edit.BodyEditor.PresetsSelector,
            _ => edit.ClothingEditor.PresetsSelector
        };
    }

    static object Category(string section, string name, bool enter)
    {
        var sel = Selector(section, enter);
        var cat = Categories.FindTab(sel, name) as CategoryViewModel;
        if (cat == null)
            throw new ArgumentException("Unknown Studio category: " + name);
        if (enter && sel.SelectedCategory?.Pointer != cat.Pointer)
            sel.SelectedCategory = cat;
        return cat;
    }

    internal static object Tab(JsonElement a)
    {
        string sec = J.Str(a, "section"), name = J.Str(a, "category");
        var cat = Category(sec, name, J.Flag(a, "enter"));
        var payload = Parameters.Payload(sec, name, cat);
        var refs = Parameters.Build(sec, name, cat);
        foreach (var field in new[]
        {
            "parameters",
            "globals"
        }

        )
        {
            if (!payload.TryGetValue(field, out var entries) || entries is not System.Collections.IEnumerable list)
                continue;
            foreach (var item in list)
            {
                if (item is not IDictionary<string, object> row || !row.TryGetValue("path", out var path))
                    continue;
                var parameter = refs.Find(r => r.Path == path?.ToString());
                if (parameter?.Target == null || parameter.Kind == "color")
                    continue;
                object value = VroidStudioMcp.Interop.Get(parameter.Target, parameter.Kind == "combined" ? "CombinedValue" : "Value");
                if (value is float || value is double)
                    row["value"] = value;
            }
        }

        return payload;
    }

    internal static object Set(JsonElement a)
    {
        var applied = new List<string>();
        foreach (var op in a.GetProperty("ops").EnumerateArray())
        {
            string sec = J.Str(op, "section"), name = J.Str(op, "category"), key = J.Str(op, "index");
            var cat = Category(sec, name, true);
            var found = Parameters.Build(sec, name, cat).Find(r => r.Path == key || r.Key == key);
            if (found == null)
                throw new ArgumentException("Slider no longer exists: " + key);
            string raw = J.Str(op, "value");
            object value;
            if (found.Kind == "color")
            {
                if (!ParamCodec.TryParseColor(raw, out var color))
                    throw new ArgumentException("Invalid color " + raw);
                value = color;
            }
            else
                value = float.Parse(raw, CultureInfo.InvariantCulture);
            VroidStudioMcp.Interop.Invoke(found.Target, found.Kind == "color" ? (found.Setter ?? "set_Color") : found.Kind == "combined" ? "set_CombinedValue" : "set_Value", new[] { value });
            applied.Add(found.Path);
        }

        LiteHooks.ActiveEditRoot.CurrentFile.EditModelTransform?._modelTransform?.ModelUpdater?.DangerouslyRunAvatarUpdateSynchronously();
        return applied;
    }

    internal static object CategoriesFor(string sec)
    {
        var sel = Selector(sec, false);
        var rows = new List<object>();
        foreach (var name in Categories.TabNames(sel))
        {
            var cat = Categories.FindTab(sel, name);
            rows.Add(new { name, kind = Parameters.TabKind(sec, name, Categories.ParamCount(cat) > 0), parameters = Categories.ParamCount(cat), presets = Categories.PresetCount(cat) });
        }

        return rows;
    }
}
