using System;
using System.Collections.Generic;
using System.Text.Json;
using UnityEngine;
using Il2CppInterop.Runtime.InteropTypes;
using VRoidCore.Editing;
using VRoidCore.Editing.Query;
using VRoidCore.Editing.History.Command;
using VRoidCore.Common.SpecificTypes;
using NativeModel = VRoidCore.Common.SpecificTypes.Model;
using Cmd = VRoidCore.Editing.History.Command.ISyncCommand<VRoidCore.Editing.Context.HistoryManagerContext, VRoidCore.Common.SpecificTypes.Model>;
using Color = UnityEngine.Color;
using Obj = UnityEngine.Object;

namespace VroidLiteCodexCompanion;
internal static class EditorData
{
    internal static Context Ctx => LiteHooks.ActiveEditRoot?.CurrentFile?.model?.engine?.Context ?? throw new InvalidOperationException("No active native editing context");
    internal static NativeModel Model => Ctx.ActiveModel;

    static void Run(Il2CppObjectBase op) => Ctx.ExecuteSyncCommand(op.Cast<Cmd>());
    static string Short(string type) => type.Substring(type.LastIndexOf('.') + 1);
    internal static string Category()
    {
        var e = LiteHooks.ActiveEditRoot;
        return e.EditMode.ToString() switch
        {
            "FaceEditor" => e.FaceEditor?.PresetsSelector?.SelectedCategory?.Name,
            "HairEditor" => e.HairEditor?.PresetsSelector?.SelectedCategory?.Name,
            "ClothingEditor" => e.ClothingEditor?.PresetsSelector?.SelectedCategory?.Name,
            "BodyEditor" => e.BodyEditor?.PresetsSelector?.SelectedCategory?.Name,
            "AccessoryEditor" => e.AccessoryEditor?.SelectedInstance?.TranslatedDisplayName,
            _ => null
        };
    }

    internal static object Values()
    {
        var weights = new Dictionary<string, object>();
        var iter = Model._transferables.GetEnumerator();
        while (iter.MoveNext())
        {
            var item = iter.Current;
            var c = item.Value.Collection;
            string part = Short(item.Value.TypeId);
            var dict = c.Global?.BoneTransformParameters;
            if (dict != null)
            {
                var e = dict.GetEnumerator();
                while (e.MoveNext())
                {
                    var kv = e.Current;
                    weights[part + "/" + kv.Key] = kv.Value;
                }
            }

            if (c.Common?.colors != null)
            {
                var e = c.Common.colors.GetEnumerator();
                while (e.MoveNext())
                {
                    var kv = e.Current;
                    var color = kv.Value.Value;
                    weights[part + "/" + kv.Key] = new[]
                    {
                        color.r,
                        color.g,
                        color.b,
                        color.a
                    };
                }
            }
        }

        return weights;
    }

    static EditableImageRasterLayerPath ResolveLayer(JsonElement p)
    {
        var transferable = J.Str(p, "transferable");
        var canvas = J.Str(p, "canvas_id");
        var node = J.Str(p, "layer_id");
        var imgPath = new EditableImagePath(transferable, canvas);
        var model = Model;
        var collection = model.GetCollection(transferable);
        var img = collection.Common.images[canvas];
        if (img.editableImage == null && img.embeddedImage != null && node == "base-" + canvas)
        {
            var encoded = collection.Blob.Blobs[img.embeddedImage.GetBlobId(0)];
            var texture = new Texture2D(2, 2, TextureFormat.RGBA32, false);
            try
            {
                if (!ImageConversion.LoadImage(texture, encoded))
                    throw new ArgumentException("Could not decode the embedded base image");
                var size = new VRoidCore.Draw.TiledBitmap.BitmapSize(texture.width, texture.height);
                Color32[] colors = texture.GetPixels32();
                var bytes = new byte[colors.Length * 4];
                for (int i = 0; i < colors.Length; i++)
                {
                    var c = colors[i];
                    bytes[i * 4] = c.r;
                    bytes[i * 4 + 1] = c.g;
                    bytes[i * 4 + 2] = c.b;
                    bytes[i * 4 + 3] = c.a;
                }

                var raster = new InactiveRasterLayer(size, bytes, VRoidCore.Common.Revision.Revision.Initial);
                var props = new LayerTreeParameterSet
                {
                    Name = "Base color",
                    Opacity = 1,
                    Visibility = true
                };
                var root = new InactiveLayerGroup();
                root.Children.Add(InactiveLayerTree.CreateRasterLayer(node, props, raster));
                img.SetEditableImage(new EditableImage(size, root, true));
            }
            finally
            {
                Obj.Destroy(texture);
            }
        }

        return new EditableImageRasterLayerPath(imgPath, node);
    }

    internal static object Layers()
    {
        var result = new List<object>();
        var model = Model;
        var e = model._transferables.GetEnumerator();
        while (e.MoveNext())
        {
            var kv = e.Current;
            var tr = kv.Value;
            var ims = tr.Collection.Common?.images;
            if (ims == null)
                continue;
            var entries = ims.GetEnumerator();
            while (entries.MoveNext())
            {
                var row = entries.Current;
                if (row.Value.editableImage == null)
                {
                    if (row.Value.embeddedImage != null)
                    {
                        var ts = tr.Collection.Common.textures.GetEnumerator();
                        while (ts.MoveNext())
                        {
                            var tex = ts.Current.Value;
                            if (tex.ImageIdOverride != row.Key || (tex.MergeKey ?? "").IndexOf("nml", StringComparison.OrdinalIgnoreCase) >= 0)
                                continue;
                            result.Add(new { part = Short(tr.TypeId), transferable = kv.Key, canvas_id = row.Key, layer_id = "base-" + row.Key, name = tex.MergeKey ?? Short(tr.TypeId), embedded = true, visible = true, opacity = 1f, blend_code = 0 });
                            break;
                        }
                    }

                    continue;
                }

                var path = new EditableImagePath(kv.Key, row.Key);
                var layers = new GetEditableImageRasterLayersQuery(path).Execute(model);
                foreach (var layer in layers)
                {
                    var props = new GetEditableImageLayerTreeParameterSetQuery(layer).Execute(model);
                    result.Add(new { part = Short(tr.TypeId), transferable = kv.Key, canvas_id = row.Key, layer_id = layer.NodeId, name = props.Name, visible = props.Visibility, opacity = props.Opacity, blend_code = (int)props.CompositionMode, size = new[] { row.Value.editableImage.TiledBitmapProperty.bitmapSize.x, row.Value.editableImage.TiledBitmapProperty.bitmapSize.y } });
                }
            }
        }

        return result;
    }

    static byte[] EmbeddedBytes(VRoidCore.Common.SpecificTypes.SpecificCollection collection, VRoidCore.Common.SpecificTypes.EmbeddedImage img)
    {
        return collection.Blob.Blobs[img.GetBlobId(0)];
    }

    internal static object ReadLayer(JsonElement p)
    {
        var part = J.Str(p, "transferable");
        var canvas = J.Str(p, "canvas_id");
        var id = J.Str(p, "layer_id");
        var collection = Model.GetCollection(part);
        var image = collection.Common.images[canvas];
        byte[] data;
        if (image.editableImage == null && image.embeddedImage != null)
            data = EmbeddedBytes(collection, image.embeddedImage);
        else
        {
            var path = new EditableImageRasterLayerPath(new EditableImagePath(part, canvas), id);
            var buf = new GetRasterLayerContentQuery(path).Execute(Model);
            var tex = new Texture2D(buf.size.x, buf.size.y, TextureFormat.RGBA32, false);
            try
            {
                tex.LoadRawTextureData(buf.rgbaBytes);
                tex.Apply(false);
                data = ImageConversion.EncodeToPNG(tex);
            }
            finally
            {
                Obj.Destroy(tex);
            }
        }

        return new
        {
            png = data
        };
    }

    internal static object ChangeLayer(JsonElement p)
    {
        var path = ResolveLayer(p);
        var model = Model;
        if (p.TryGetProperty("png", out var input))
        {
            var tex = new Texture2D(2, 2, TextureFormat.RGBA32, false);
            try
            {
                if (!ImageConversion.LoadImage(tex, Convert.FromBase64String(input.GetString())))
                    throw new ArgumentException("Invalid image");
                var size = model.GetEditableImage(path.EditableImagePath).TiledBitmapProperty.bitmapSize;
                if (tex.width != size.x || tex.height != size.y)
                    throw new ArgumentException("Replacement dimensions differ from the canvas");
                Run(new LoadImageToEditableImageRasterLayerCommand(path, size, tex.GetPixels()));
            }
            finally
            {
                Obj.Destroy(tex);
            }
        }
        else
        {
            var change = Il2CppInterop.Runtime.DelegateSupport.ConvertDelegate<Il2CppSystem.Action<LayerTreeParameterSet>>(new Action<LayerTreeParameterSet>(x =>
            {
                if (p.TryGetProperty("visible", out var visible))
                    x.Visibility = visible.GetBoolean();
                if (p.TryGetProperty("opacity", out var opacity))
                    x.Opacity = opacity.GetSingle();
                if (p.TryGetProperty("blend_code", out var blend))
                    x.CompositionMode = (VRoidCore.Protobuf.Specifics.CompositionMode)blend.GetInt32();
            }));
            Run(new ModifyEditableImageLayerTreeParameterSetCommand("codex-layer", path, change));
        }

        var props = new GetEditableImageLayerTreeParameterSetQuery(path).Execute(Model);
        return new
        {
            layer_id = path.NodeId,
            visible = props.Visibility,
            opacity = props.Opacity,
            blend_code = (int)props.CompositionMode
        };
    }

    internal static object LayerAlpha(JsonElement p)
    {
        var samples = new Dictionary<string, float>();
        var uv = p.GetProperty("uv");
        var model = Model;
        foreach (var layer in p.GetProperty("layers").EnumerateArray())
        {
            if (J.Flag(layer, "embedded"))
                continue;
            var path = new EditableImageRasterLayerPath(new EditableImagePath(J.Str(layer, "transferable"), J.Str(layer, "canvas_id")), J.Str(layer, "layer_id"));
            var raster = new GetRasterLayerContentQuery(path).Execute(model);
            if (raster?.rgbaBytes == null)
                continue;
            int w = raster.size.x, h = raster.size.y;
            int x = Math.Clamp((int)Math.Round(uv[0].GetSingle() * (w - 1)), 0, w - 1);
            int y = Math.Clamp((int)Math.Round(uv[1].GetSingle() * (h - 1)), 0, h - 1);
            samples[path.NodeId] = raster.rgbaBytes[(y * w + x) * 4 + 3] / 255f;
        }

        return samples;
    }

    internal static object Paint(JsonElement p)
    {
        var path = ResolveLayer(p);
        var raster = new GetRasterLayerContentQuery(path).Execute(Model);
        int w = raster.size.x, h = raster.size.y;
        byte[] bytes = raster.rgbaBytes;
        if (bytes == null || bytes.Length != 4 * w * h)
            throw new InvalidOperationException("Layer did not supply a full RGBA bitmap");
        var points = new List<Vector2>();
        foreach (var a in p.GetProperty("uv").EnumerateArray())
            points.Add(new Vector2(a[0].GetSingle() * (w - 1), a[1].GetSingle() * (h - 1)));
        if (points.Count == 0)
            throw new ArgumentException("Empty brush stroke");
        string hex = J.Str(p, "color", "#231727").TrimStart('#');
        if (hex.Length == 6)
            hex += "ff";
        var rgba = Convert.FromHexString(hex);
        if (rgba.Length != 4)
            throw new ArgumentException("Use #RRGGBB or #RRGGBBAA");
        float radius = J.Num(p, "width", 3) / 2;
        // Accumulate brush coverage before alpha compositing to keep opacity constant at joins.
        var coverage = new Dictionary<int, float>();
        for (int k = 0; k < points.Count; k++)
        {
            var a = points[Math.Max(0, k - 1)];
            var b = points[k];
            var d = b - a;
            float len = d.sqrMagnitude;
            int minX = Math.Max(0, (int)Math.Floor(Math.Min(a.x, b.x) - radius - 1)), maxX = Math.Min(w - 1, (int)Math.Ceiling(Math.Max(a.x, b.x) + radius + 1));
            int minY = Math.Max(0, (int)Math.Floor(Math.Min(a.y, b.y) - radius - 1)), maxY = Math.Min(h - 1, (int)Math.Ceiling(Math.Max(a.y, b.y) + radius + 1));
            for (int y = minY; y <= maxY; y++)
                for (int x = minX; x <= maxX; x++)
                {
                    var pt = new Vector2(x, y);
                    float t = len > 0 ? Math.Clamp(Vector2.Dot(pt - a, d) / len, 0, 1) : 0;
                    float alpha = Math.Clamp(radius + .5f - (pt - a - t * d).magnitude, 0, 1) * rgba[3] / 255f;
                    int ix = (y * w + x) * 4;
                    if (alpha > 0 && (!coverage.TryGetValue(ix, out var old) || alpha > old))
                        coverage[ix] = alpha;
                }
        }

        foreach (var hit in coverage)
        {
            int ix = hit.Key;
            float sa = hit.Value, da = bytes[ix + 3] / 255f, oa = sa + da * (1 - sa);
            for (int j = 0; j < 3; j++)
                bytes[ix + j] = (byte)Math.Round((rgba[j] * sa + bytes[ix + j] * da * (1 - sa)) / oa);
            bytes[ix + 3] = (byte)Math.Round(255 * oa);
        }

        var tex = new Texture2D(w, h, TextureFormat.RGBA32, false);
        try
        {
            tex.LoadRawTextureData(bytes);
            tex.Apply(false);
            Run(new LoadImageToEditableImageRasterLayerCommand(path, raster.size, tex.GetPixels()));
        }
        finally
        {
            Obj.Destroy(tex);
        }

        return new
        {
            layer_id = path.NodeId,
            width = w,
            height = h,
            painted_texels = coverage.Count
        };
    }

    static readonly Dictionary<string, BrushHairStrandPath> strands = new();
    static readonly Dictionary<string, VRoid.Studio.AccessoryEditor.InstanceItem.ViewModel.InstanceItemViewModel> accessories = new();
    internal static object Items()
    {
        strands.Clear();
        accessories.Clear();
        var result = new List<object>();
        var e = Model._transferables.GetEnumerator();
        while (e.MoveNext())
        {
            var kv = e.Current;
            var hair = kv.Value.Collection.Addition?.Hair;
            if (hair == null)
                continue;
            var groups = hair.BrushHairGroups.GetEnumerator();
            while (groups.Cast<Il2CppSystem.Collections.IEnumerator>().MoveNext())
            {
                var group = groups.Current;
                var items = group._hairs;
                for (int i = 0; i < items.Count; i++)
                {
                    var gp = new BrushHairGroupletPath(new BrushHairGroupPath(kv.Key, group.Id), items[i].Id);
                    var s = items[i].Strands.GetEnumerator();
                    while (s.Cast<Il2CppSystem.Collections.IEnumerator>().MoveNext())
                    {
                        var strand = s.Current;
                        strands[strand.Id] = new BrushHairStrandPath(gp, strand.Id);
                        result.Add(new { id = strand.Id, kind = "strand", part = Short(kv.Value.TypeId), group = group.Id, name = strand.Name?.UserDefinedString ?? strand.Name?.FallbackString ?? strand.Id, points = strand.ControlPoints.Count, renderers = new[] { "HairStrand-" + strand.Id.Replace("-", "") } });
                    }
                }
            }
        }

        var instances = LiteHooks.ActiveEditRoot.AccessoryEditor?.Instances;
        if (instances != null)
            foreach (var item in instances)
            {
                string id = item.transferableInfo.Id;
                accessories[id] = item;
                var renderers = new List<string>();
                foreach (var r in StudioFrame.Live())
                    foreach (var b in r.bones)
                        if (b && b.name.StartsWith(id + "_"))
                        {
                            renderers.Add(r.name);
                            break;
                        }

                result.Add(new { id, kind = "accessory", part = Short(item.transferableInfo.GroupType), name = item.TranslatedDisplayName, renderers, pivot = StudioFrame.Pixel(item.PartOriginGlobalPosition) });
            }

        return result;
    }

    internal static void SelectItem(string id, string category)
    {
        var edit = LiteHooks.ActiveEditRoot;
        if (strands.ContainsKey(id))
        {
            edit.EditMode = VRoid.Studio.EditRootScreen.EditMode.HairEditor;
            var sel = edit.HairEditor.PresetsSelector;
            if (!string.IsNullOrEmpty(category) && VroidStudioMcp.Categories.FindTab(sel, category)is VRoid.Studio.ModelPresetsSelector.CategoryViewModel cat)
                sel.SelectedCategory = cat;
        }
        else if (accessories.ContainsKey(id))
        {
            edit.EditMode = VRoid.Studio.EditRootScreen.EditMode.AccessoryEditor;
            foreach (var item in edit.AccessoryEditor.Instances)
                if (item.transferableInfo.Id == id)
                {
                    edit.AccessoryEditor.SelectedInstance = item;
                    accessories[id] = item;
                    break;
                }
        }
    }

    internal static object ItemMeshes(string id)
    {
        var rows = StudioFrame.Live();
        var names = new List<string>();
        if (accessories.ContainsKey(id))
        {
            foreach (var r in rows)
                foreach (var bone in r.bones)
                    if (bone && bone.name.StartsWith(id + "_"))
                    {
                        names.Add(r.name);
                        break;
                    }

            return new
            {
                renderers = names
            };
        }

        var path = strands[id].Cast<IHairStrandPath>();
        var mesh = new GetHairStrandMeshQuery(path).Execute(Model);
        Vector3[] v = mesh.Vertices;
        float best = float.MaxValue;
        string found = null;
        float second = float.MaxValue;
        foreach (var r in rows)
        {
            if (!r.name.StartsWith("HairStrand-") || r.sharedMesh.vertexCount != v.Length)
                continue;
            Vector3[] candidate = r.sharedMesh.vertices;
            float score = 0;
            for (int j = 0; j < v.Length; j += Math.Max(1, v.Length / 24))
                score += (candidate[j] - v[j]).sqrMagnitude;
            if (score < best)
            {
                second = best;
                best = score;
                found = r.name;
            }
            else if (score < second)
                second = score;
        }

        if (found != null && best < 1e-6f)
            names.Add(found);
        return new
        {
            renderers = names,
            coincident = second < 1e-6f
        };
    }

    internal static object Move(JsonElement p)
    {
        string id = J.Str(p, "id");
        var delta = J.Vec(p, "delta");
        var rot = J.Vec(p, "rotation");
        if (strands.TryGetValue(id, out var path))
        {
            var iface = path.Cast<IHairStrandPath>();
            var model = Model;
            int count = new GetHairStrandControlPointCountQuery(iface).Execute(model);
            int first = (int)J.Num(p, "point", -1);
            if (first >= count || first < -1)
                throw new ArgumentException("Control point out of range");
            var points = new List<ControlPoint>();
            for (int i = 0; i < count; i++)
                points.Add(new GetHairStrandControlPointQuery(iface, i).Execute(model));
            var center = points[0].Point;
            var rotation = Quaternion.Euler(rot);
            var before = new List<float[]>();
            var after = new List<float[]>();
            for (int i = 0; i < count; i++)
            {
                if (first >= 0 && first != i)
                    continue;
                var cp = points[i];
                before.Add(StudioFrame.XYZ(cp.Point));
                cp.Point = center + rotation * (cp.Point - center) + delta;
                cp.Normal = rotation * cp.Normal;
                Run(new MoveBrushHairStrandControlPointCommand(path, i, cp));
                after.Add(StudioFrame.XYZ(new GetHairStrandControlPointQuery(iface, i).Execute(Model).Point));
            }

            return new
            {
                id,
                before,
                after,
                unit = "guide-local metres"
            };
        }

        if (accessories.TryGetValue(id, out var accessory))
        {
            var origin = new GetPartOriginQuery(id).Execute(Model);
            var old = origin.Transform;
            var change = old;
            change.Position += delta;
            change.Rotation = old.Rotation * Quaternion.Euler(rot);
            Run(new SetPartOriginTransformCommand(id, change));
            var now = new GetPartOriginQuery(id).Execute(Model).Transform;
            return new
            {
                id,
                before = StudioFrame.XYZ(old.Position),
                after = StudioFrame.XYZ(now.Position),
                rotation = StudioFrame.XYZ(now.Rotation.eulerAngles),
                pivot = StudioFrame.Pixel(accessory.PartOriginGlobalPosition),
                unit = "parent-bone local metres/degrees"
            };
        }

        throw new ArgumentException("Select an item from strand list");
    }
}
