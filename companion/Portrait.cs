using System;
using System.Text.Json;
using System.Collections.Generic;
using UnityEngine;
using Obj = UnityEngine.Object;

namespace VroidLiteCodexCompanion;
internal static partial class StudioFrame
{
    internal const int GhostLayer = 29, ImportLayer = 30;
    internal static Camera Lens;
    internal static int Size = 640;
    static GameObject ghost;
    static readonly List<Obj> frozenAssets = new();
    static readonly Dictionary<string, string> Channels = new(StringComparer.OrdinalIgnoreCase)
    {
        ["blink"] = "Fcl_EYE_Close",
        ["blink_l"] = "Fcl_EYE_Close_L",
        ["blink_r"] = "Fcl_EYE_Close_R",
        ["smile"] = "Fcl_ALL_Joy",
        ["a"] = "Fcl_MTH_A",
        ["i"] = "Fcl_MTH_I",
        ["u"] = "Fcl_MTH_U",
        ["e"] = "Fcl_MTH_E",
        ["o"] = "Fcl_MTH_O"
    };
    internal static int Samples = 2;
    static readonly List<(Light light, Vector3 pos, Quaternion rot, Color color, float power)> lighting = new();
    internal static float[] XY(Vector2 p) => new[]
    {
        p.x,
        p.y
    };
    internal static float[] XYZ(Vector3 p) => new[]
    {
        p.x,
        p.y,
        p.z
    };
    internal static float[] Pixel(Vector3 p)
    {
        var v = Lens.WorldToViewportPoint(p);
        return new[]
        {
            v.x * Size - .5f,
            (1 - v.y) * Size - .5f
        };
    }

    internal static Camera Source()
    {
        foreach (var cam in Camera.allCameras)
            if (cam.name == "NormalLayerCamera")
                return cam;
        throw new InvalidOperationException("Studio avatar camera is unavailable");
    }

    static Quaternion headRest = Quaternion.identity, leftRest = Quaternion.identity, rightRest = Quaternion.identity;
    static Color ambient;
    static float ambientPower;
    static void CaptureRig()
    {
        lighting.Clear();
        ambient = RenderSettings.ambientLight;
        ambientPower = RenderSettings.ambientIntensity;
        foreach (var l in Obj.FindObjectsOfType<Light>())
            lighting.Add((l, l.transform.position, l.transform.rotation, l.color, l.intensity));
        var rows = Live();
        headRest = Bone(rows, "J_Bip_C_Head")?.localRotation ?? Quaternion.identity;
        leftRest = Eye(rows, "L")?.localRotation ?? Quaternion.identity;
        rightRest = Eye(rows, "R")?.localRotation ?? Quaternion.identity;
    }

    internal static void Lock(int size)
    {
        if (!Lens)
        {
            var obj = new GameObject("Codex portrait camera");
            Lens = obj.AddComponent<Camera>();
            Lens.enabled = false;
        }

        Size = size;
        var src = Source();
        Lens.CopyFrom(src);
        Lens.enabled = false;
        Lens.transform.SetPositionAndRotation(src.transform.position, src.transform.rotation);
        Lens.targetTexture = null;
        Lens.ResetProjectionMatrix();
        Lens.aspect = 1;
        Lens.rect = new Rect(0, 0, 1, 1);
        Lens.clearFlags = CameraClearFlags.SolidColor;
        Lens.backgroundColor = new Color(.82f, .83f, .86f, 1);
        Lens.cullingMask = src.cullingMask;
        Lens.useOcclusionCulling = false;
        WarmPool(Live());
        if (lighting.Count == 0 || !lighting[0].light)
            CaptureRig();
    }

    internal static object CameraInfo() => new
    {
        position = XYZ(Lens.transform.position),
        rotation = XYZ(Lens.transform.eulerAngles),
        projection = Lens.orthographic ? "orthographic" : "perspective",
        fov = Lens.fieldOfView,
        ortho_size = Lens.orthographicSize,
        size = Size,
        lights = lighting.Count
    };
    internal static SkinnedMeshRenderer[] Live()
    {
        var list = new List<SkinnedMeshRenderer>();
        foreach (var r in Obj.FindObjectsOfType<SkinnedMeshRenderer>())
            if (r.enabled && r.sharedMesh && r.gameObject.layer != GhostLayer && r.gameObject.layer != ImportLayer)
                list.Add(r);
        return list.ToArray();
    }

    internal static SkinnedMeshRenderer Face(SkinnedMeshRenderer[] rows)
    {
        foreach (var r in rows)
            if (r.name == "Face")
                return r;
        foreach (var r in rows)
            if (r.sharedMesh.GetBlendShapeIndex("Fcl_MTH_A") >= 0)
                return r;
        throw new InvalidOperationException("No avatar face mesh is active");
    }

    internal static Transform Bone(SkinnedMeshRenderer[] rows, string name)
    {
        var face = Face(rows);
        foreach (var b in face.bones)
            if (b && b.name == name)
                return b;
        foreach (var b in face.bones)
            for (var t = b; t != null; t = t.parent)
                if (t.name == name)
                    return t;
        return null;
    }

    internal static Transform Eye(SkinnedMeshRenderer[] rows, string side)
    {
        var face = Face(rows);
        foreach (var b in face.bones)
            if (b && b.name.IndexOf("_" + side + "_", StringComparison.OrdinalIgnoreCase) >= 0 && (b.name.EndsWith("Eye", StringComparison.OrdinalIgnoreCase) || b.name.EndsWith("FaceEye", StringComparison.OrdinalIgnoreCase)))
                return b;
        return null;
    }

    internal static void Forget()
    {
        if (ghost)
        {
            ghost.SetActive(false);
            Obj.Destroy(ghost);
            ghost = null;
        }

        foreach (var asset in frozenAssets)
            if (asset)
                Obj.Destroy(asset);
        frozenAssets.Clear();
    }

    internal static void Freeze()
    {
        Forget();
        CaptureRig();
        var rows = Live();
        ghost = new GameObject("Codex baseline");
        ghost.SetActive(false);
        var map = new Dictionary<int, Transform>();
        var mats = new Dictionary<int, Material>();
        var texs = new Dictionary<int, Texture>();
        Transform CopyBone(Transform src)
        {
            if (!src)
                return ghost.transform;
            int id = src.GetInstanceID();
            if (map.TryGetValue(id, out var found))
                return found;
            var parent = CopyBone(src.parent);
            var t = new GameObject(src.name).transform;
            t.gameObject.layer = GhostLayer;
            t.SetParent(parent, false);
            t.localPosition = src.localPosition;
            t.localRotation = src.localRotation;
            t.localScale = src.localScale;
            map[id] = t;
            return t;
        }

        Material CopyMaterial(Material src)
        {
            if (!src)
                return null;
            if (mats.TryGetValue(src.GetInstanceID(), out var hit))
                return hit;
            var mat = new Material(src);
            mats[src.GetInstanceID()] = mat;
            frozenAssets.Add(mat);
            foreach (string prop in src.GetTexturePropertyNames())
            {
                var tex = src.GetTexture(prop);
                if (!tex || tex.dimension != UnityEngine.Rendering.TextureDimension.Tex2D)
                    continue;
                if (!texs.TryGetValue(tex.GetInstanceID(), out var copy))
                {
                    var rt = new RenderTexture(tex.width, tex.height, 0, RenderTextureFormat.ARGB32);
                    rt.wrapMode = tex.wrapMode;
                    rt.filterMode = tex.filterMode;
                    var previous = RenderTexture.active;
                    try
                    {
                        Graphics.Blit(tex, rt);
                    }
                    finally
                    {
                        RenderTexture.active = previous;
                    }

                    copy = rt;
                    texs[tex.GetInstanceID()] = rt;
                    frozenAssets.Add(rt);
                }

                mat.SetTexture(prop, copy);
            }

            return mat;
        }

        foreach (var r in rows)
        {
            var target = CopyBone(r.transform).gameObject.AddComponent<SkinnedMeshRenderer>();
            var mesh = Obj.Instantiate(r.sharedMesh);
            frozenAssets.Add(mesh);
            target.sharedMesh = mesh;
            var original = r.bones;
            var bones = new Transform[original.Length];
            for (int i = 0; i < bones.Length; i++)
                bones[i] = original[i] ? CopyBone(original[i]) : null;
            target.bones = bones;
            if (r.rootBone)
                target.rootBone = CopyBone(r.rootBone);
            var materials = r.sharedMaterials;
            var copies = new Material[materials.Length];
            for (int i = 0; i < copies.Length; i++)
                copies[i] = CopyMaterial(materials[i]);
            target.sharedMaterials = copies;
            var materialBlock = new MaterialPropertyBlock();
            r.GetPropertyBlock(materialBlock);
            target.SetPropertyBlock(materialBlock);
            target.localBounds = r.localBounds;
            target.updateWhenOffscreen = true;
            for (int i = 0; i < mesh.blendShapeCount; i++)
                target.SetBlendShapeWeight(i, r.GetBlendShapeWeight(i));
        }
    }

    // Unity normally skins once per engine frame. Bake explicitly so a same-tick
    // offscreen render sees the just-applied bones and expression weights.
    static readonly List<(Mesh mesh, MeshRenderer renderer)> pool = new();
    static void WarmPool(SkinnedMeshRenderer[] rows)
    {
        while (pool.Count < rows.Length)
        {
            var go = new GameObject("Codex pose mesh");
            go.layer = 28;
            var mesh = new Mesh();
            mesh.MarkDynamic();
            go.AddComponent<MeshFilter>().sharedMesh = mesh;
            var renderer = go.AddComponent<MeshRenderer>();
            renderer.enabled = false;
            pool.Add((mesh, renderer));
        }
    }

    internal static byte[] RenderPose(SkinnedMeshRenderer[] rows, HashSet<string> names = null, bool only = false)
    {
        const int layer = 28;
        WarmPool(rows);
        try
        {
            for (int i = 0; i < rows.Length; i++)
            {
                var slot = pool[i];
                var r = rows[i];
                if (names != null && names.Contains(r.name) != only)
                {
                    slot.renderer.enabled = false;
                    continue;
                }

                var tr = slot.renderer.transform;
                tr.SetParent(r.transform, false);
                tr.localPosition = Vector3.zero;
                tr.localRotation = Quaternion.identity;
                tr.localScale = Vector3.one;
                r.BakeMesh(slot.mesh);
                slot.mesh.RecalculateBounds();
                slot.renderer.localBounds = slot.mesh.bounds;
                slot.renderer.sharedMaterials = r.sharedMaterials;
                var block = new MaterialPropertyBlock();
                r.GetPropertyBlock(block);
                slot.renderer.SetPropertyBlock(block);
                slot.renderer.enabled = true;
            }

            return Render(1 << layer);
        }
        finally
        {
            foreach (var slot in pool)
                if (slot.renderer)
                {
                    slot.renderer.enabled = false;
                    slot.renderer.transform.SetParent(null, false);
                }
        }
    }

    internal static byte[] Render(int mask)
    {
        var rt = RenderTexture.GetTemporary(Size, Size, 24, RenderTextureFormat.ARGB32, RenderTextureReadWrite.Default, Math.Max(1, Samples));
        var tex = new Texture2D(Size, Size, TextureFormat.RGB24, false);
        var previous = RenderTexture.active;
        var oldTarget = Lens.targetTexture;
        int oldMask = Lens.cullingMask;
        var restore = new List<Action>();
        try
        {
            var oldAmbient = RenderSettings.ambientLight;
            float oldPower = RenderSettings.ambientIntensity;
            restore.Add(() =>
            {
                RenderSettings.ambientLight = oldAmbient;
                RenderSettings.ambientIntensity = oldPower;
            });
            RenderSettings.ambientLight = ambient;
            RenderSettings.ambientIntensity = ambientPower;
            foreach (var entry in lighting)
            {
                var l = entry.light;
                if (!l)
                    continue;
                var pos = l.transform.position;
                var rot = l.transform.rotation;
                var col = l.color;
                float power = l.intensity;
                int lm = l.cullingMask;
                restore.Add(() =>
                {
                    l.transform.SetPositionAndRotation(pos, rot);
                    l.color = col;
                    l.intensity = power;
                    l.cullingMask = lm;
                });
                l.transform.SetPositionAndRotation(entry.pos, entry.rot);
                l.color = entry.color;
                l.intensity = entry.power;
                l.cullingMask = lm | mask;
            }

            Lens.cullingMask = mask;
            Lens.targetTexture = rt;
            Lens.Render();
            RenderTexture.active = rt;
            tex.ReadPixels(new Rect(0, 0, Size, Size), 0, 0);
            tex.Apply(false);
            return ImageConversion.EncodeToPNG(tex);
        }
        finally
        {
            foreach (var f in restore)
                f();
            RenderTexture.active = previous;
            Lens.targetTexture = oldTarget;
            Lens.cullingMask = oldMask;
            RenderTexture.ReleaseTemporary(rt);
            Obj.Destroy(tex);
        }
    }

    internal static object Frame(JsonElement p)
    {
        bool baseline = J.Flag(p, "baseline"), pixels = J.Flag(p, "pixels", true);
        if (!Lens)
            Lock(640);
        if (baseline && !ghost)
            throw new InvalidOperationException("Set a baseline first");
        if (baseline)
            ghost.SetActive(true);
        var restore = new List<Action>();
        try
        {
            if (p.TryGetProperty("camera", out var camera))
            {
                var oldPos = Lens.transform.position;
                var oldRot = Lens.transform.rotation;
                var oldSize = Size;
                bool ortho = Lens.orthographic;
                float fov = Lens.fieldOfView, os = Lens.orthographicSize;
                restore.Add(() =>
                {
                    Lens.transform.SetPositionAndRotation(oldPos, oldRot);
                    Lens.orthographic = ortho;
                    Lens.orthographicSize = os;
                    Lens.fieldOfView = fov;
                    Size = oldSize;
                });
                Lens.transform.SetPositionAndRotation(J.Vec(camera, "position"), Quaternion.Euler(J.Vec(camera, "rotation")));
                Lens.orthographic = J.Str(camera, "projection") == "orthographic";
                Lens.fieldOfView = J.Num(camera, "fov", 20);
                Lens.orthographicSize = J.Num(camera, "ortho_size", 5);
                Size = (int)J.Num(camera, "size", 640);
            }

            var rows = baseline ? (SkinnedMeshRenderer[])ghost.GetComponentsInChildren<SkinnedMeshRenderer>() : Live();
            var face = Face(rows);
            var pose = p.TryGetProperty("pose", out var ps) ? ps : default;
            var actual = new Dictionary<string, float>();
            float Read(string key) => J.Num(pose, key);
            for (int n = 0; n < face.sharedMesh.blendShapeCount; n++)
            {
                string shape = face.sharedMesh.GetBlendShapeName(n);
                if (!shape.StartsWith("Fcl_") || Channels.ContainsValue(shape))
                    continue;
                int index = n;
                float old = face.GetBlendShapeWeight(index);
                if (old != 0)
                {
                    restore.Add(() => face.SetBlendShapeWeight(index, old));
                    face.SetBlendShapeWeight(index, 0);
                }
            }

            foreach (var pair in Channels)
            {
                int i = face.sharedMesh.GetBlendShapeIndex(pair.Value);
                float value = Read(pair.Key);
                if (i < 0)
                {
                    if (value != 0)
                        throw new InvalidOperationException("Missing expression " + pair.Value);
                    continue;
                }

                float old = face.GetBlendShapeWeight(i);
                restore.Add(() => face.SetBlendShapeWeight(i, old));
                face.SetBlendShapeWeight(i, 100 * value);
                if (value != 0)
                    actual[pair.Key] = face.GetBlendShapeWeight(i) / 100;
            }

            void Rotate(Transform t, Vector3 delta, string label)
            {
                if (!t)
                {
                    if (delta.sqrMagnitude > 0)
                        throw new InvalidOperationException("Missing bone " + label);
                    return;
                }

                var old = t.localRotation;
                restore.Add(() => t.localRotation = old);
                var rest = label == "head" ? headRest : label == "L eye" ? leftRest : rightRest;
                t.localRotation = rest * Quaternion.Euler(delta);
            }

            Rotate(Bone(rows, "J_Bip_C_Head"), new Vector3(Read("pitch"), Read("yaw"), Read("tilt")), "head");
            foreach (var side in new[]
            {
                "L",
                "R"
            }

            )
                Rotate(Eye(rows, side), new Vector3(-Read("gaze_y"), Read("gaze_x"), 0), side + " eye");
            var geometry = Geometry.Analyze(rows, p);
            byte[] picture = pixels ? RenderPose(rows) : null;
            byte[] hidden = null, isolated = null;
            if (pixels && p.TryGetProperty("highlight", out var highlight))
            {
                var names = new HashSet<string>();
                foreach (var n in highlight.EnumerateArray())
                    names.Add(n.GetString());
                hidden = RenderPose(rows, names, false);
                isolated = RenderPose(rows, names, true);
            }

            return new
            {
                png = picture,
                hidden,
                isolated,
                camera = CameraInfo(),
                geometry,
                actual
            };
        }
        finally
        {
            foreach (var f in restore)
                f();
            if (baseline && ghost)
                ghost.SetActive(false);
        }
    }
}

internal static class J
{
    internal static bool Flag(JsonElement p, string k, bool d = false) => p.ValueKind == JsonValueKind.Object && p.TryGetProperty(k, out var v) ? v.GetBoolean() : d;
    internal static float Num(JsonElement p, string k, float d = 0) => p.ValueKind == JsonValueKind.Object && p.TryGetProperty(k, out var v) ? v.GetSingle() : d;
    internal static string Str(JsonElement p, string k, string d = null) => p.ValueKind == JsonValueKind.Object && p.TryGetProperty(k, out var v) ? v.GetString() : d;
    internal static Vector3 Vec(JsonElement p, string k) => p.TryGetProperty(k, out var a) ? new Vector3(a[0].GetSingle(), a[1].GetSingle(), a[2].GetSingle()) : Vector3.zero;
}
