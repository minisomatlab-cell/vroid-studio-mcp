// In-engine Unity scene, pose/expression, 3D BakeMesh surface raycast, zero-drift anchor projection,
// lighting lock, and real offscreen VRM 1.0/0.0 reload verification (via bundled UniVRM10).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using Il2CppInterop.Runtime;
using UnityEngine;
using UniGLTF;
using UniVRM10;

namespace VroidLiteCompanion;

internal static class LiteScene
{
    private static readonly Dictionary<int, Quaternion> RestRotations = new();
    private static readonly List<Animator> PausedAnimators = new();
    private static readonly Dictionary<string, string[]> ExpressionAliases = new(StringComparer.OrdinalIgnoreCase)
    {
        ["blink"] = new[] { "Fcl_EYE_Close", "EyeClose", "Blink" },
        ["blinkLeft"] = new[] { "Fcl_EYE_Close_L", "EyeClose_L", "Blink_L" },
        ["blinkRight"] = new[] { "Fcl_EYE_Close_R", "EyeClose_R", "Blink_R" },
        ["aa"] = new[] { "Fcl_MTH_A", "MTH_A", "A" },
        ["ih"] = new[] { "Fcl_MTH_I", "MTH_I", "I" },
        ["ou"] = new[] { "Fcl_MTH_U", "MTH_U", "U" },
        ["ee"] = new[] { "Fcl_MTH_E", "MTH_E", "E" },
        ["oh"] = new[] { "Fcl_MTH_O", "MTH_O", "O" },
        ["happy"] = new[] { "Fcl_ALL_Joy", "Fcl_EYE_Joy", "Joy" },
        ["joy"] = new[] { "Fcl_ALL_Joy", "Fcl_EYE_Joy", "Joy" },
        ["angry"] = new[] { "Fcl_ALL_Angry", "Angry" },
        ["sad"] = new[] { "Fcl_ALL_Sorrow", "Sorrow" },
        ["sorrow"] = new[] { "Fcl_ALL_Sorrow", "Sorrow" },
        ["relaxed"] = new[] { "Fcl_ALL_Fun", "Fun" },
        ["fun"] = new[] { "Fcl_ALL_Fun", "Fun" },
        ["surprised"] = new[] { "Fcl_ALL_Surprised", "Fcl_EYE_Surprised", "Surprised" },
        ["neutral"] = new[] { "Fcl_ALL_Neutral", "Neutral" },
    };

    internal static void ResetRestPoseCache()
    {
        ResumeAvatarAnimators();
        RestRotations.Clear();
    }

    private static void PauseAvatarAnimators()
    {
        var anims = UnityEngine.Object.FindObjectsOfType<Animator>();
        if (anims == null) return;
        for (int i = 0; i < anims.Length; i++)
        {
            var a = anims[i];
            if (a != null && a.enabled && a.gameObject.activeInHierarchy && a.transform.position.magnitude <= 20f)
            {
                a.enabled = false;
                if (!PausedAnimators.Contains(a)) PausedAnimators.Add(a);
            }
        }
    }

    private static void ResumeAvatarAnimators()
    {
        for (int i = 0; i < PausedAnimators.Count; i++)
        {
            var a = PausedAnimators[i];
            if (a != null) a.enabled = true;
        }
        PausedAnimators.Clear();
    }

    internal static Camera ResolvePreviewCamera(out RenderTexture rt, out Rect crop)
    {
        rt = VroidStudioMcp.Screenshot.ResolvePreviewRT();
        if (rt != null && rt.width > 0 && rt.height > 0)
        {
            // PreviewCrop(w, h) returns pixel coordinates; normalize to [0..1] viewport space.
            var pxCrop = VroidStudioMcp.Screenshot.PreviewCrop(rt.width, rt.height);
            crop = new Rect(
                pxCrop.x / rt.width,
                pxCrop.y / rt.height,
                pxCrop.width / rt.width,
                pxCrop.height / rt.height);
        }
        else
        {
            crop = new Rect(0f, 0f, 1f, 1f);
        }
        var cams = Camera.allCameras;
        if (cams != null)
        {
            if (rt != null)
            {
                for (int i = 0; i < cams.Length; i++)
                {
                    var c = cams[i];
                    if (c != null && c.enabled && c.targetTexture != null && c.targetTexture.Pointer == rt.Pointer)
                        return c;
                }
            }
            for (int i = 0; i < cams.Length; i++)
            {
                var c = cams[i];
                if (c != null && c.enabled && c.name.Contains("Normal", StringComparison.OrdinalIgnoreCase))
                    return c;
            }
            if (cams.Length > 0) return cams[0];
        }
        return Camera.main;
    }

    internal static SkinnedMeshRenderer GetFaceSmr()
    {
        var edit = LiteHooks.ActiveEditRoot;
        try
        {
            var face = edit?.FaceEditor?.GetFaceSMR();
            if (face != null) return face;
        }
        catch { }
        var smrs = UnityEngine.Object.FindObjectsOfType<SkinnedMeshRenderer>();
        if (smrs != null)
        {
            for (int i = 0; i < smrs.Length; i++)
            {
                var s = smrs[i];
                if (s != null && s.gameObject.activeInHierarchy && s.sharedMesh != null && s.sharedMesh.blendShapeCount > 5)
                    return s;
            }
        }
        return null;
    }

    private static List<Light> FindActiveLights()
    {
        var list = new List<Light>();
        try
        {
            var objs = UnityEngine.Object.FindObjectsOfType(Il2CppType.Of<Light>());
            if (objs != null)
            {
                for (int i = 0; i < objs.Length; i++)
                {
                    var l = objs[i]?.TryCast<Light>();
                    if (l != null && l.gameObject.activeInHierarchy) list.Add(l);
                }
            }
        }
        catch { }
        return list;
    }

    private static string GetTransformPath(Transform t)
    {
        if (t == null) return null;
        var parts = new List<string>();
        var cur = t;
        int guard = 0;
        while (cur != null && guard++ < 12)
        {
            parts.Add(cur.name);
            cur = cur.parent;
        }
        parts.Reverse();
        return string.Join("/", parts);
    }

    internal static Dictionary<HumanBodyBones, Transform> GetBones()
    {
        var map = new Dictionary<HumanBodyBones, Transform>();
        var nameMap = new (string pat, HumanBodyBones bone)[]
        {
            ("J_Bip_C_Head", HumanBodyBones.Head),
            ("J_Bip_C_Neck", HumanBodyBones.Neck),
            ("J_Adj_L_FaceEye", HumanBodyBones.LeftEye),
            ("J_Adj_R_FaceEye", HumanBodyBones.RightEye),
            ("J_Bip_C_Hips", HumanBodyBones.Hips),
            ("J_Bip_C_Chest", HumanBodyBones.Chest),
        };

        // 1. Prefer the exact bone Transforms skinning the active Face SkinnedMeshRenderer (plus its parent chain).
        var face = GetFaceSmr();
        if (face != null)
        {
            void ScanChain(Transform t)
            {
                var cur = t;
                int guard = 0;
                while (cur != null && guard++ < 16)
                {
                    foreach (var (pat, bone) in nameMap)
                        if (!map.ContainsKey(bone) && string.Equals(cur.name, pat, StringComparison.OrdinalIgnoreCase))
                            map[bone] = cur;
                    cur = cur.parent;
                }
            }
            if (face.rootBone != null) ScanChain(face.rootBone);
            if (face.bones != null)
            {
                var fbs = face.bones;
                for (int k = 0; k < fbs.Length; k++)
                {
                    var bt = fbs[k];
                    if (bt == null) continue;
                    foreach (var (pat, bone) in nameMap)
                        if (!map.ContainsKey(bone) && string.Equals(bt.name, pat, StringComparison.OrdinalIgnoreCase))
                            map[bone] = bt;
                    ScanChain(bt);
                }
            }
        }

        // 2. Fallback: active Animator (isHuman)
        if (!map.ContainsKey(HumanBodyBones.Head) || !map.ContainsKey(HumanBodyBones.LeftEye))
        {
            var anims = UnityEngine.Object.FindObjectsOfType<Animator>();
            if (anims != null)
            {
                foreach (var a in anims)
                {
                    if (a == null || !a.gameObject.activeInHierarchy || !a.isHuman || a.transform.position.magnitude > 20f)
                        continue;
                    foreach (var b in new[] { HumanBodyBones.Head, HumanBodyBones.Neck, HumanBodyBones.LeftEye, HumanBodyBones.RightEye, HumanBodyBones.Hips, HumanBodyBones.Chest })
                    {
                        var t = a.GetBoneTransform(b);
                        if (t != null && !map.ContainsKey(b)) map[b] = t;
                    }
                    if (map.ContainsKey(HumanBodyBones.Head)) break;
                }
            }
        }

        // 3. Fallback: scan all active SkinnedMeshRenderers
        if (!map.ContainsKey(HumanBodyBones.Head) || !map.ContainsKey(HumanBodyBones.LeftEye))
        {
            var smrs = UnityEngine.Object.FindObjectsOfType<SkinnedMeshRenderer>();
            if (smrs != null)
            {
                for (int i = 0; i < smrs.Length; i++)
                {
                    var s = smrs[i];
                    if (s == null || !s.gameObject.activeInHierarchy || s.transform.position.magnitude > 20f || s.bones == null)
                        continue;
                    var bs = s.bones;
                    for (int k = 0; k < bs.Length; k++)
                    {
                        var bt = bs[k];
                        if (bt == null) continue;
                        foreach (var (pat, bone) in nameMap)
                            if (!map.ContainsKey(bone) && string.Equals(bt.name, pat, StringComparison.OrdinalIgnoreCase))
                                map[bone] = bt;
                    }
                }
            }
        }
        return map;
    }

    private static Quaternion GetRestRotation(Transform t)
    {
        int id = t.GetInstanceID();
        if (!RestRotations.TryGetValue(id, out var q))
        {
            q = t.localRotation;
            RestRotations[id] = q;
        }
        return q;
    }

    internal static object GetRichStatus()
    {
        var edit = LiteHooks.ActiveEditRoot;
        var face = GetFaceSmr();
        var bones = GetBones();
        var cam = ResolvePreviewCamera(out var rt, out var crop);

        var bsNames = new List<string>();
        if (face != null && face.sharedMesh != null)
        {
            int n = face.sharedMesh.blendShapeCount;
            for (int i = 0; i < n; i++) bsNames.Add(face.sharedMesh.GetBlendShapeName(i));
        }

        string activeCategory = null;
        try
        {
            if (edit != null)
            {
                if (edit.IsFaceEditorActive) activeCategory = edit.FaceEditor?.SelectedCategory?.ToString();
                else if (edit.IsAccessoryEditorActive) activeCategory = edit.AccessoryEditor?.InstanceTranslatedDisplayName;
            }
        }
        catch { }

        bool isUnsaved = false;
        try { isUnsaved = edit?._mainActionHandler?.IsUnSaved ?? false; } catch { }

        static string ToHex(Color c)
        {
            int r = Math.Clamp((int)Math.Round(c.r * 255f), 0, 255);
            int g = Math.Clamp((int)Math.Round(c.g * 255f), 0, 255);
            int b = Math.Clamp((int)Math.Round(c.b * 255f), 0, 255);
            return $"#{r:X2}{g:X2}{b:X2}";
        }

        var lights = new List<object>();
        foreach (var l in FindActiveLights())
        {
            var e = l.transform.eulerAngles;
            lights.Add(new
            {
                name = l.name,
                type = l.type.ToString(),
                intensity = l.intensity,
                euler = new[] { Math.Round(e.x, 2), Math.Round(e.y, 2), Math.Round(e.z, 2) },
                color = ToHex(l.color),
            });
        }

        var bonePaths = new Dictionary<string, string>();
        foreach (var kv in bones) bonePaths[kv.Key.ToString()] = GetTransformPath(kv.Value);

        var faceBoneNames = new List<string>();
        if (face != null && face.bones != null)
        {
            for (int i = 0; i < Math.Min(16, face.bones.Length); i++)
                if (face.bones[i] != null) faceBoneNames.Add(GetTransformPath(face.bones[i]));
        }

        float ambient = 1f;
        try { ambient = RenderSettings.ambientLight.grayscale; } catch { }

        return new
        {
            in_edit = edit != null && edit.IsEditModelActive,
            edit_mode = edit != null ? edit.EditMode.ToString() : null,
            active_category = activeCategory,
            is_unsaved = isUnsaved,
            can_undo = edit != null && edit.GetCanUndo(),
            can_redo = edit != null && edit.GetCanRedo(),
            blendshape_count = bsNames.Count,
            blendshapes = bsNames,
            bones = bones.Keys.Select(k => k.ToString()).ToList(),
            bone_paths = bonePaths,
            face_root_bone = GetTransformPath(face?.rootBone),
            face_bones = faceBoneNames,
            lights,
            ambient_intensity = Math.Round(ambient, 3),
            camera = cam != null ? new
            {
                name = cam.name,
                rt_size = rt != null ? new[] { rt.width, rt.height } : null,
                crop = new[] { crop.x, crop.y, crop.width, crop.height },
                fov = cam.fieldOfView,
                orthographic = cam.orthographic,
                ortho_size = cam.orthographicSize,
                position = new[] { cam.transform.position.x, cam.transform.position.y, cam.transform.position.z },
                rotation = new[] { cam.transform.eulerAngles.x, cam.transform.eulerAngles.y, cam.transform.eulerAngles.z },
            } : null,
        };
    }

    // ---------- Scene Lighting Lock ----------
    private static bool TryParseHexColor(string hex, out Color color)
    {
        color = Color.white;
        if (string.IsNullOrWhiteSpace(hex)) return false;
        hex = hex.Trim().TrimStart('#');
        if (hex.Length != 6) return false;
        if (int.TryParse(hex.Substring(0, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out int r)
            && int.TryParse(hex.Substring(2, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out int g)
            && int.TryParse(hex.Substring(4, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out int b))
        {
            color = new Color(r / 255f, g / 255f, b / 255f, 1f);
            return true;
        }
        return false;
    }

    internal static object HandleLight(JsonElement p)
    {
        var activeLights = FindActiveLights();
        Light dirLight = activeLights.FirstOrDefault(l => l.type == LightType.Directional && !l.name.Contains("Thumbnail", StringComparison.OrdinalIgnoreCase))
            ?? activeLights.FirstOrDefault(l => l.type == LightType.Directional);
        if (dirLight != null)
        {
            if (p.TryGetProperty("euler", out var ev) && ev.ValueKind == JsonValueKind.Array && ev.GetArrayLength() == 3)
            {
                dirLight.transform.eulerAngles = new Vector3(ev[0].GetSingle(), ev[1].GetSingle(), ev[2].GetSingle());
            }
            if (p.TryGetProperty("intensity", out var iv) && iv.ValueKind == JsonValueKind.Number)
            {
                dirLight.intensity = iv.GetSingle();
            }
            if (p.TryGetProperty("color", out var cv) && cv.ValueKind == JsonValueKind.String)
            {
                if (TryParseHexColor(cv.GetString(), out var col)) dirLight.color = col;
            }
        }
        float ambientOut = 1f;
        try
        {
            if (p.TryGetProperty("ambient_intensity", out var av) && av.ValueKind == JsonValueKind.Number)
            {
                float a = Math.Clamp(av.GetSingle(), 0f, 3f);
                RenderSettings.ambientLight = new Color(a, a, a, 1f);
            }
            ambientOut = RenderSettings.ambientLight.grayscale;
        }
        catch { }

        string hexCol = "#FFFFFF";
        if (dirLight != null)
        {
            var c = dirLight.color;
            hexCol = $"#{Math.Clamp((int)Math.Round(c.r * 255f), 0, 255):X2}{Math.Clamp((int)Math.Round(c.g * 255f), 0, 255):X2}{Math.Clamp((int)Math.Round(c.b * 255f), 0, 255):X2}";
        }
        return new
        {
            light = dirLight != null ? new
            {
                name = dirLight.name,
                intensity = dirLight.intensity,
                euler = new[] { dirLight.transform.eulerAngles.x, dirLight.transform.eulerAngles.y, dirLight.transform.eulerAngles.z },
                color = hexCol,
            } : null,
            ambient_intensity = Math.Round(ambientOut, 3),
        };
    }

    // ---------- Live Pose / Expression Control ----------
    private static int FindBlendShape(Mesh mesh, string key)
    {
        int n = mesh.blendShapeCount;
        // Exact match first
        for (int i = 0; i < n; i++)
            if (string.Equals(mesh.GetBlendShapeName(i), key, StringComparison.OrdinalIgnoreCase))
                return i;
        // Alias table match
        if (ExpressionAliases.TryGetValue(key, out var aliases))
        {
            foreach (var alias in aliases)
            {
                for (int i = 0; i < n; i++)
                    if (string.Equals(mesh.GetBlendShapeName(i), alias, StringComparison.OrdinalIgnoreCase))
                        return i;
            }
            foreach (var alias in aliases)
            {
                for (int i = 0; i < n; i++)
                    if (mesh.GetBlendShapeName(i).Contains(alias, StringComparison.OrdinalIgnoreCase))
                        return i;
            }
        }
        // Suffix / substring fallback
        for (int i = 0; i < n; i++)
            if (mesh.GetBlendShapeName(i).EndsWith("_" + key, StringComparison.OrdinalIgnoreCase))
                return i;
        return -1;
    }

    private static Dictionary<string, object> ApplyPoseInternal(JsonElement pose)
    {
        // Pause VRoid's idle Animator so manual head/neck/eye bone rotations are not overwritten each frame.
        PauseAvatarAnimators();
        var face = GetFaceSmr();
        var bones = GetBones();
        var appliedBs = new Dictionary<string, float>();
        var missingBs = new List<string>();

        // Reset blendshapes to 0 first so each pose is deterministic.
        if (face != null && face.sharedMesh != null)
        {
            int count = face.sharedMesh.blendShapeCount;
            for (int i = 0; i < count; i++) face.SetBlendShapeWeight(i, 0f);

            if (pose.TryGetProperty("weights", out var wObj) && wObj.ValueKind == JsonValueKind.Object)
            {
                foreach (var kv in wObj.EnumerateObject())
                {
                    float w = Math.Clamp(kv.Value.GetSingle(), 0f, 1f);
                    int idx = FindBlendShape(face.sharedMesh, kv.Name);
                    if (idx >= 0)
                    {
                        face.SetBlendShapeWeight(idx, w * 100f);
                        appliedBs[face.sharedMesh.GetBlendShapeName(idx)] = w;
                    }
                    else missingBs.Add(kv.Name);
                }
            }
        }

        // Apply Head rotation (yaw/pitch/roll in degrees)
        float headYaw = pose.TryGetProperty("head_yaw", out var hy) ? hy.GetSingle() : 0f;
        float headPitch = pose.TryGetProperty("head_pitch", out var hp) ? hp.GetSingle() : 0f;
        float headRoll = pose.TryGetProperty("head_roll", out var hr) ? hr.GetSingle() : 0f;
        if (bones.TryGetValue(HumanBodyBones.Head, out var headT))
        {
            var rest = GetRestRotation(headT);
            headT.localRotation = rest * Quaternion.Euler(headPitch, headYaw, headRoll);
        }

        // Apply Gaze rotation on LeftEye & RightEye (positive yaw = avatar's left, positive pitch = up)
        float gazeYaw = pose.TryGetProperty("gaze_yaw", out var gy) ? gy.GetSingle() : 0f;
        float gazePitch = pose.TryGetProperty("gaze_pitch", out var gp) ? gp.GetSingle() : 0f;
        foreach (var eb in new[] { HumanBodyBones.LeftEye, HumanBodyBones.RightEye })
        {
            if (bones.TryGetValue(eb, out var eyeT))
            {
                var rest = GetRestRotation(eyeT);
                eyeT.localRotation = rest * Quaternion.Euler(-gazePitch, gazeYaw, 0f);
            }
        }

        return new Dictionary<string, object>
        {
            ["applied_blendshapes"] = appliedBs,
            ["missing_blendshapes"] = missingBs,
            ["head"] = new[] { headYaw, headPitch, headRoll },
            ["gaze"] = new[] { gazeYaw, gazePitch },
        };
    }

    internal static object ResetPose()
    {
        var face = GetFaceSmr();
        if (face != null && face.sharedMesh != null)
        {
            int count = face.sharedMesh.blendShapeCount;
            for (int i = 0; i < count; i++) face.SetBlendShapeWeight(i, 0f);
        }
        var bones = GetBones();
        foreach (var kv in bones)
        {
            if (RestRotations.TryGetValue(kv.Value.GetInstanceID(), out var q))
                kv.Value.localRotation = q;
        }
        ResumeAvatarAnimators();
        return new { reset = true };
    }

    private static byte[] RenderCameraToPng(Camera cam, RenderTexture rt, Rect crop)
    {
        cam.Render();
        var prev = RenderTexture.active;
        RenderTexture tmp = null;
        try
        {
            RenderTexture src = rt;
            if (rt.antiAliasing > 1)
            {
                tmp = RenderTexture.GetTemporary(rt.width, rt.height, 0, RenderTextureFormat.ARGB32);
                Graphics.Blit(rt, tmp);
                src = tmp;
            }
            RenderTexture.active = src;
            int x = Math.Clamp((int)Math.Round(crop.x * src.width), 0, src.width - 1);
            int y = Math.Clamp((int)Math.Round(crop.y * src.height), 0, src.height - 1);
            int w = Math.Clamp((int)Math.Round(crop.width * src.width), 1, src.width - x);
            int h = Math.Clamp((int)Math.Round(crop.height * src.height), 1, src.height - y);
            var tex = new Texture2D(w, h, TextureFormat.RGBA32, false);
            try
            {
                tex.ReadPixels(new Rect(x, y, w, h), 0, 0);
                tex.Apply(false, false);
                var arr = ImageConversion.EncodeToPNG(tex);
                byte[] bytes = new byte[arr.Length];
                for (int i = 0; i < arr.Length; i++) bytes[i] = arr[i];
                return bytes;
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(tex);
            }
        }
        finally
        {
            RenderTexture.active = prev;
            if (tmp != null) RenderTexture.ReleaseTemporary(tmp);
        }
    }

    internal static object ApplyPoseAndCapture(JsonElement p)
    {
        var applied = ApplyPoseInternal(p);
        bool capture = !p.TryGetProperty("capture", out var cv) || cv.GetBoolean();
        bool restore = p.TryGetProperty("restore", out var rv) && rv.GetBoolean();
        string b64 = null;
        if (capture)
        {
            var cam = ResolvePreviewCamera(out var rt, out var crop);
            if (cam == null || rt == null) throw new InvalidOperationException("preview camera unavailable");
            b64 = Convert.ToBase64String(RenderCameraToPng(cam, rt, crop));
        }
        if (restore) ResetPose();
        applied["png_base64"] = b64;
        applied["restored"] = restore;
        return applied;
    }

    internal static IEnumerator RunPoseSequence(PendingCall call)
    {
        var p = call.Payload;
        if (!p.TryGetProperty("poses", out var posesEl) || posesEl.ValueKind != JsonValueKind.Array)
        {
            call.Fail("poses array is required");
            yield break;
        }
        bool restore = !p.TryGetProperty("restore", out var rv) || rv.GetBoolean();
        var cam = ResolvePreviewCamera(out var rt, out var crop);
        if (cam == null || rt == null) { call.Fail("preview camera unavailable"); yield break; }

        var frames = new List<object>();
        try
        {
            int idx = 0;
            foreach (var pose in posesEl.EnumerateArray())
            {
                string label = pose.TryGetProperty("name", out var nv) && nv.ValueKind == JsonValueKind.String
                    ? nv.GetString() : $"pose_{idx}";
                var info = ApplyPoseInternal(pose);
                yield return null; // let transforms/springbones settle 1 frame
                // Re-apply right before synchronous cam.Render() so Animator/FaceEditor cannot overwrite bones/blendshapes.
                ApplyPoseInternal(pose);
                byte[] png = RenderCameraToPng(cam, rt, crop);
                info["name"] = label;
                info["png_base64"] = Convert.ToBase64String(png);
                frames.Add(info);
                idx++;
            }
        }
        finally
        {
            if (restore) ResetPose();
        }
        call.Succeed(new { frames, restored = restore });
    }

    // ---------- 3D BakeMesh Surface Raycast & Projection ----------
    private static string GuessPart(string meshName, string matName)
    {
        string s = ((meshName ?? "") + " " + (matName ?? "")).ToLowerInvariant();
        if (s.Contains("eyeliner")) return "Eyeliner";
        if (s.Contains("eyelash")) return "Eyelash";
        if (s.Contains("eyebrow")) return "Eyebrow";
        if (s.Contains("iris") || s.Contains("eye_iris")) return "Iris";
        if (s.Contains("highlight")) return "EyeHighlight";
        if (s.Contains("eyewhite") || s.Contains("sclera")) return "Sclera";
        if (s.Contains("mouth")) return "Mouth";
        if (s.Contains("face")) return "FaceSkin";
        if (s.Contains("hair")) return "Hair";
        if (s.Contains("body") || s.Contains("skin")) return "BodySkin";
        if (s.Contains("tops") || s.Contains("bottoms") || s.Contains("onepiece") || s.Contains("cloth") || s.Contains("shoe") || s.Contains("sock")) return "Outfit";
        if (s.Contains("accessory") || s.Contains("cap") || s.Contains("glasses")) return "Accessory";
        return "Other";
    }

    private static bool RayTriangle(Vector3 orig, Vector3 dir, Vector3 v0, Vector3 v1, Vector3 v2, out float t, out float u, out float v)
    {
        t = u = v = 0f;
        const float eps = 1e-7f;
        Vector3 e1 = v1 - v0;
        Vector3 e2 = v2 - v0;
        Vector3 h = Vector3.Cross(dir, e2);
        float a = Vector3.Dot(e1, h);
        if (a > -eps && a < eps) return false;
        float f = 1f / a;
        Vector3 s = orig - v0;
        u = f * Vector3.Dot(s, h);
        if (u < 0f || u > 1f) return false;
        Vector3 q = Vector3.Cross(s, e1);
        v = f * Vector3.Dot(dir, q);
        if (v < 0f || u + v > 1f) return false;
        t = f * Vector3.Dot(e2, q);
        return t > eps;
    }

    private sealed class BakedEntry : IDisposable
    {
        public SkinnedMeshRenderer Smr;
        public Mesh Mesh;
        public Vector3[] WorldVerts;
        public Vector2[] Uvs;
        public Matrix4x4 LocalToWorld;
        public void Dispose() { if (Mesh != null) UnityEngine.Object.DestroyImmediate(Mesh); }
    }

    private static List<BakedEntry> BakeActiveSkinnedMeshes(float maxWorldRadius = 20f)
    {
        var list = new List<BakedEntry>();
        var smrs = UnityEngine.Object.FindObjectsOfType<SkinnedMeshRenderer>();
        if (smrs == null) return list;
        for (int i = 0; i < smrs.Length; i++)
        {
            var smr = smrs[i];
            if (smr == null || !smr.enabled || !smr.gameObject.activeInHierarchy || smr.sharedMesh == null) continue;
            // Ignore any offscreen temporary verification avatars placed far away (e.g. x >= 200).
            if (smr.transform.position.magnitude > maxWorldRadius) continue;
            var baked = new Mesh();
            smr.BakeMesh(baked, true);
            var rawVerts = baked.vertices;
            var rawUvs = baked.uv;
            var m = Matrix4x4.TRS(smr.transform.position, smr.transform.rotation, Vector3.one);
            var wv = new Vector3[rawVerts.Length];
            for (int k = 0; k < rawVerts.Length; k++) wv[k] = m.MultiplyPoint3x4(rawVerts[k]);
            var uvs = new Vector2[rawUvs.Length];
            for (int k = 0; k < rawUvs.Length; k++) uvs[k] = rawUvs[k];
            list.Add(new BakedEntry { Smr = smr, Mesh = baked, WorldVerts = wv, Uvs = uvs, LocalToWorld = m });
        }
        return list;
    }

    private static Ray ScreenPixelToRay(Camera cam, Rect crop, float px, float py, float imgW, float imgH)
    {
        float uImg = (px + 0.5f) / imgW;
        float vImg = 1f - (py + 0.5f) / imgH; // top-left px -> bottom-left viewport
        float vx = crop.x + uImg * crop.width;
        float vy = crop.y + vImg * crop.height;
        return cam.ViewportPointToRay(new Vector3(vx, vy, 0f));
    }

    private static float[] WorldToScreenPixel(Camera cam, Rect crop, Vector3 world, float imgW, float imgH, out bool inFront)
    {
        Vector3 vp = cam.WorldToViewportPoint(world);
        inFront = vp.z > 0f;
        float uImg = (vp.x - crop.x) / crop.width;
        float vImg = (vp.y - crop.y) / crop.height;
        float px = uImg * imgW;
        float py = (1f - vImg) * imgH;
        return new[] { (float)Math.Round(px, 2), (float)Math.Round(py, 2) };
    }

    internal static object SurfacePick(JsonElement p)
    {
        var cam = ResolvePreviewCamera(out var rt, out var crop);
        if (cam == null || rt == null) throw new InvalidOperationException("preview camera unavailable");
        float imgW = p.TryGetProperty("width", out var wv) ? wv.GetSingle() : (float)Math.Round(crop.width * rt.width);
        float imgH = p.TryGetProperty("height", out var hv) ? hv.GetSingle() : (float)Math.Round(crop.height * rt.height);

        var queryPoints = new List<(float x, float y)>();
        if (p.TryGetProperty("points", out var pts) && pts.ValueKind == JsonValueKind.Array)
        {
            foreach (var pt in pts.EnumerateArray())
                queryPoints.Add((pt[0].GetSingle(), pt[1].GetSingle()));
        }
        else if (p.TryGetProperty("point", out var pt) && pt.ValueKind == JsonValueKind.Array)
        {
            queryPoints.Add((pt[0].GetSingle(), pt[1].GetSingle()));
        }
        else throw new ArgumentException("point or points is required");

        string filterMat = p.TryGetProperty("material", out var fm) && fm.ValueKind == JsonValueKind.String ? fm.GetString() : null;
        var bakedList = BakeActiveSkinnedMeshes();
        try
        {
            var allResults = new List<List<object>>();
            foreach (var (px, py) in queryPoints)
            {
                Ray ray = ScreenPixelToRay(cam, crop, px, py, imgW, imgH);
                var hits = new List<(float depth, object data)>();
                foreach (var entry in bakedList)
                {
                    if (!entry.Smr.bounds.IntersectRay(ray)) continue;
                    var mats = entry.Smr.sharedMaterials;
                    int subCount = entry.Mesh.subMeshCount;
                    for (int sub = 0; sub < subCount; sub++)
                    {
                        var mat = (mats != null && sub < mats.Length) ? mats[sub] : null;
                        string matName = mat != null ? mat.name : $"submesh_{sub}";
                        if (!string.IsNullOrEmpty(filterMat) && !string.Equals(matName, filterMat, StringComparison.OrdinalIgnoreCase))
                            continue;
                        if (matName.Contains("Outline", StringComparison.OrdinalIgnoreCase)) continue;

                        var tris = entry.Mesh.GetTriangles(sub);
                        int triCount = tris.Length / 3;
                        Texture mainTex = null;
                        try { mainTex = mat != null ? mat.mainTexture : null; } catch { }
                        int[] texSize = mainTex != null ? new[] { mainTex.width, mainTex.height } : null;

                        for (int ti = 0; ti < triCount; ti++)
                        {
                            int i0 = tris[ti * 3], i1 = tris[ti * 3 + 1], i2 = tris[ti * 3 + 2];
                            if (RayTriangle(ray.origin, ray.direction, entry.WorldVerts[i0], entry.WorldVerts[i1], entry.WorldVerts[i2], out float t, out float u, out float v))
                            {
                                float w0 = 1f - u - v;
                                Vector3 worldPt = w0 * entry.WorldVerts[i0] + u * entry.WorldVerts[i1] + v * entry.WorldVerts[i2];
                                float[] uvTopLeft = null;
                                if (entry.Uvs.Length > Math.Max(i0, Math.Max(i1, i2)))
                                {
                                    Vector2 uv = w0 * entry.Uvs[i0] + u * entry.Uvs[i1] + v * entry.Uvs[i2];
                                    uvTopLeft = new[] { (float)Math.Round(uv.x, 5), (float)Math.Round(1f - uv.y, 5) };
                                }
                                hits.Add((t, new
                                {
                                    mesh = entry.Smr.name,
                                    material = matName,
                                    part_guess = GuessPart(entry.Smr.name, matName),
                                    submesh = sub,
                                    triangle = ti,
                                    bary = new[] { Math.Round(u, 5), Math.Round(v, 5) },
                                    uv = uvTopLeft,
                                    texture_size = texSize,
                                    depth = Math.Round(t, 5),
                                    world_pos = new[] { Math.Round(worldPt.x, 5), Math.Round(worldPt.y, 5), Math.Round(worldPt.z, 5) },
                                }));
                            }
                        }
                    }
                }
                hits.Sort((a, b) => a.depth.CompareTo(b.depth));
                allResults.Add(hits.Take(12).Select(x => x.data).ToList());
            }

            if (p.TryGetProperty("points", out _))
                return new { size = new[] { (int)imgW, (int)imgH }, results = allResults };
            return new { size = new[] { (int)imgW, (int)imgH }, hits = allResults[0] };
        }
        finally
        {
            foreach (var b in bakedList) b.Dispose();
        }
    }

    // ---------- Zero-Drift 3D Barycentric Anchor Evaluation & Lower-Face Silhouette Widths ----------
    internal static object EvalAnchors(JsonElement p)
    {
        var cam = ResolvePreviewCamera(out var rt, out var crop);
        if (cam == null || rt == null) throw new InvalidOperationException("preview camera unavailable");
        float imgW = p.TryGetProperty("width", out var wv) ? wv.GetSingle() : (float)Math.Round(crop.width * rt.width);
        float imgH = p.TryGetProperty("height", out var hv) ? hv.GetSingle() : (float)Math.Round(crop.height * rt.height);

        var bonePoints = new Dictionary<string, float[]>();
        var bones = GetBones();
        foreach (var kv in new[] { ("left.pupil", HumanBodyBones.LeftEye), ("right.pupil", HumanBodyBones.RightEye), ("head", HumanBodyBones.Head) })
        {
            if (bones.TryGetValue(kv.Item2, out var bt))
            {
                bonePoints[kv.Item1] = WorldToScreenPixel(cam, crop, bt.position, imgW, imgH, out _);
            }
        }

        var bakedList = BakeActiveSkinnedMeshes();
        try
        {
            // Prefer true geometric iris centers from Face's EyeIris submesh (J_Adj_*_FaceEye bone pivots sit slightly inward).
            var faceForPupils = GetFaceSmr();
            var faceEntryP = faceForPupils != null ? bakedList.FirstOrDefault(e => e.Smr.Pointer == faceForPupils.Pointer) : null;
            if (faceEntryP != null)
            {
                var matsP = faceEntryP.Smr.sharedMaterials;
                var irisVerts = new HashSet<int>();
                for (int s = 0; s < faceEntryP.Mesh.subMeshCount; s++)
                {
                    string mn = (matsP != null && s < matsP.Length && matsP[s] != null) ? matsP[s].name.ToLowerInvariant() : "";
                    if (mn.Contains("eyeiris") || mn.Contains("iris"))
                    {
                        var tr = faceEntryP.Mesh.GetTriangles(s);
                        for (int k = 0; k < tr.Length; k++) irisVerts.Add(tr[k]);
                    }
                }
                if (irisVerts.Count >= 6)
                {
                    // Split iris vertices by head-local X (positive X vs negative X around their mean X)
                    float meanX = 0f;
                    foreach (int vi in irisVerts) meanX += faceEntryP.WorldVerts[vi].x;
                    meanX /= irisVerts.Count;
                    Vector3 sumA = Vector3.zero, sumB = Vector3.zero;
                    int cntA = 0, cntB = 0;
                    foreach (int vi in irisVerts)
                    {
                        var v = faceEntryP.WorldVerts[vi];
                        if (v.x >= meanX) { sumA += v; cntA++; }
                        else { sumB += v; cntB++; }
                    }
                    if (cntA > 0 && cntB > 0)
                    {
                        Vector3 cA = sumA / cntA;
                        Vector3 cB = sumB / cntB;
                        // Match cA / cB to LeftEye / RightEye using bone proximity so side labeling is always right.
                        Vector3 leftWorld = cB, rightWorld = cA;
                        if (bones.TryGetValue(HumanBodyBones.LeftEye, out var le) && bones.TryGetValue(HumanBodyBones.RightEye, out var re))
                        {
                            if (Vector3.Distance(cA, le.position) + Vector3.Distance(cB, re.position)
                                < Vector3.Distance(cB, le.position) + Vector3.Distance(cA, re.position))
                            {
                                leftWorld = cA;
                                rightWorld = cB;
                            }
                        }
                        bonePoints["left.pupil"] = WorldToScreenPixel(cam, crop, leftWorld, imgW, imgH, out _);
                        bonePoints["right.pupil"] = WorldToScreenPixel(cam, crop, rightWorld, imgW, imgH, out _);
                    }
                }
            }

            var anchorPoints = new Dictionary<string, object>();
            if (p.TryGetProperty("anchors", out var anc) && anc.ValueKind == JsonValueKind.Object)
            {
                foreach (var kv in anc.EnumerateObject())
                {
                    var obj = kv.Value;
                    string meshName = obj.GetProperty("mesh").GetString();
                    int sub = obj.GetProperty("submesh").GetInt32();
                    int tri = obj.GetProperty("triangle").GetInt32();
                    float u = obj.GetProperty("bary")[0].GetSingle();
                    float v = obj.GetProperty("bary")[1].GetSingle();
                    var entry = bakedList.FirstOrDefault(e => string.Equals(e.Smr.name, meshName, StringComparison.OrdinalIgnoreCase));
                    if (entry == null || sub >= entry.Mesh.subMeshCount) continue;
                    var tris = entry.Mesh.GetTriangles(sub);
                    if ((tri + 1) * 3 > tris.Length) continue;
                    int i0 = tris[tri * 3], i1 = tris[tri * 3 + 1], i2 = tris[tri * 3 + 2];
                    float w0 = 1f - u - v;
                    Vector3 worldPt = w0 * entry.WorldVerts[i0] + u * entry.WorldVerts[i1] + v * entry.WorldVerts[i2];
                    var xy = WorldToScreenPixel(cam, crop, worldPt, imgW, imgH, out bool vis);
                    anchorPoints[kv.Name] = new { xy, visible = vis };
                }
            }

            // Compute exact Face skin silhouette widths at requested Y coordinates (e.g. lower-face 25/50/75%)
            var widths = new List<object>();
            if (p.TryGetProperty("scan_ys", out var ysEl) && ysEl.ValueKind == JsonValueKind.Array)
            {
                var face = GetFaceSmr();
                var faceEntry = face != null ? bakedList.FirstOrDefault(e => e.Smr.Pointer == face.Pointer) : null;
                if (faceEntry != null)
                {
                    var projPts = new List<(float x, float y)>(faceEntry.WorldVerts.Length);
                    var mats = faceEntry.Smr.sharedMaterials;
                    var skinVertIdx = new HashSet<int>();
                    for (int s = 0; s < faceEntry.Mesh.subMeshCount; s++)
                    {
                        string mn = (mats != null && s < mats.Length && mats[s] != null) ? mats[s].name.ToLowerInvariant() : "";
                        if (mn.Contains("skin") || mn.Contains("face") && !mn.Contains("eye") && !mn.Contains("brow") && !mn.Contains("mouth") && !mn.Contains("outline"))
                        {
                            var tr = faceEntry.Mesh.GetTriangles(s);
                            for (int k = 0; k < tr.Length; k++) skinVertIdx.Add(tr[k]);
                        }
                    }
                    if (skinVertIdx.Count == 0)
                        for (int k = 0; k < faceEntry.WorldVerts.Length; k++) skinVertIdx.Add(k);

                    foreach (int vi in skinVertIdx)
                    {
                        var xy = WorldToScreenPixel(cam, crop, faceEntry.WorldVerts[vi], imgW, imgH, out bool vis);
                        if (vis) projPts.Add((xy[0], xy[1]));
                    }

                    foreach (var yVal in ysEl.EnumerateArray())
                    {
                        float targetY = yVal.GetSingle();
                        float band = Math.Max(3f, imgH * 0.008f);
                        var row = projPts.Where(pt => Math.Abs(pt.y - targetY) <= band).ToList();
                        if (row.Count >= 2)
                        {
                            float minX = row.Min(pt => pt.x);
                            float maxX = row.Max(pt => pt.x);
                            widths.Add(new { y = Math.Round(targetY, 2), x_left = Math.Round(minX, 2), x_right = Math.Round(maxX, 2), width_px = Math.Round(maxX - minX, 2) });
                        }
                        else
                        {
                            widths.Add(new { y = Math.Round(targetY, 2), width_px = (double?)null });
                        }
                    }
                }
            }

            return new { size = new[] { (int)imgW, (int)imgH }, bones = bonePoints, anchors = anchorPoints, silhouette_widths = widths };
        }
        finally
        {
            foreach (var b in bakedList) b.Dispose();
        }
    }

    internal static object ProjectWorldPoints(JsonElement p)
    {
        var cam = ResolvePreviewCamera(out var rt, out var crop);
        if (cam == null || rt == null) throw new InvalidOperationException("preview camera unavailable");
        float imgW = p.TryGetProperty("width", out var wv) ? wv.GetSingle() : (float)Math.Round(crop.width * rt.width);
        float imgH = p.TryGetProperty("height", out var hv) ? hv.GetSingle() : (float)Math.Round(crop.height * rt.height);

        // Coordinate spaces:
        // - "hair": N00 BrushHair control points are anchored relative to the head crown (PartOrigin / top of Head skin mesh).
        // - "accessory": Accessory template translations are anchored around head/eye center.
        // - "head": Raw J_Bip_C_Head bone transform.
        Vector3 origin = Vector3.zero;
        Quaternion rot = Quaternion.identity;
        string spaceName = p.TryGetProperty("space", out var sp) && sp.ValueKind == JsonValueKind.String ? sp.GetString() : "world";
        if (spaceName == "head" || spaceName == "hair" || spaceName == "accessory")
        {
            var bones = GetBones();
            if (bones.TryGetValue(HumanBodyBones.Head, out var headT))
            {
                origin = headT.position;
                rot = headT.rotation;
            }
            if (spaceName == "hair")
            {
                // Compute exact crown Y from active Head / BaseHair / Face skin SkinnedMeshRenderer bounds.
                float crownY = origin.y + 0.21f;
                var smrs = UnityEngine.Object.FindObjectsOfType<SkinnedMeshRenderer>();
                if (smrs != null)
                {
                    float bestMaxY = float.MinValue;
                    for (int i = 0; i < smrs.Length; i++)
                    {
                        var s = smrs[i];
                        if (s == null || !s.enabled || !s.gameObject.activeInHierarchy || s.transform.position.magnitude > 20f) continue;
                        if (string.Equals(s.name, "Head", StringComparison.OrdinalIgnoreCase)
                            || string.Equals(s.name, "BaseHair", StringComparison.OrdinalIgnoreCase)
                            || string.Equals(s.name, "Face", StringComparison.OrdinalIgnoreCase))
                        {
                            var b = s.bounds;
                            if (b.max.y > bestMaxY && b.max.y < origin.y + 0.45f) bestMaxY = b.max.y;
                        }
                    }
                    if (bestMaxY > origin.y + 0.08f) crownY = bestMaxY;
                }
                origin = new Vector3(origin.x, crownY, origin.z);
            }
            else if (spaceName == "accessory")
            {
                float eyeY = origin.y + 0.08f;
                if (bones.TryGetValue(HumanBodyBones.LeftEye, out var le) && bones.TryGetValue(HumanBodyBones.RightEye, out var re))
                    eyeY = 0.5f * (le.position.y + re.position.y) + 0.015f;
                origin = new Vector3(origin.x, eyeY, origin.z);
            }
        }

        // Parse local input points first so we can auto-snap to the exact live Unity HairStrand-<strand_id> mesh!
        var localPts = new List<Vector3>();
        if (p.TryGetProperty("points", out var pts) && pts.ValueKind == JsonValueKind.Array)
        {
            foreach (var pt in pts.EnumerateArray())
                localPts.Add(new Vector3(pt[0].GetSingle(), pt[1].GetSingle(), pt[2].GetSingle()));
        }

        Vector3 alignShift = Vector3.zero;
        string matchedLiveMesh = null;
        if (p.TryGetProperty("strand_id", out var sidEl) && sidEl.ValueKind == JsonValueKind.String)
        {
            string sid = (sidEl.GetString() ?? "").Replace("-", "");
            if (!string.IsNullOrEmpty(sid) && localPts.Count > 0)
            {
                var smrs = UnityEngine.Object.FindObjectsOfType<SkinnedMeshRenderer>();
                if (smrs != null)
                {
                    for (int i = 0; i < smrs.Length; i++)
                    {
                        var s = smrs[i];
                        if (s == null || !s.enabled || !s.gameObject.activeInHierarchy || s.sharedMesh == null) continue;
                        if (s.transform.position.magnitude > 20f) continue;
                        if (s.name.Replace("-", "").Contains(sid, StringComparison.OrdinalIgnoreCase))
                        {
                            // Snap polyline centroid onto the exact baked world bounding center of the live HairStrand mesh!
                            var baked = new Mesh();
                            try
                            {
                                s.BakeMesh(baked, true);
                                var verts = baked.vertices;
                                if (verts != null && verts.Length > 0)
                                {
                                    var m = Matrix4x4.TRS(s.transform.position, s.transform.rotation, Vector3.one);
                                    Vector3 vmin = m.MultiplyPoint3x4(verts[0]);
                                    Vector3 vmax = vmin;
                                    for (int k = 1; k < verts.Length; k++)
                                    {
                                        Vector3 wpt = m.MultiplyPoint3x4(verts[k]);
                                        vmin = Vector3.Min(vmin, wpt);
                                        vmax = Vector3.Max(vmax, wpt);
                                    }
                                    Vector3 liveCenter = (vmin + vmax) * 0.5f;
                                    Vector3 localMin = localPts[0], localMax = localPts[0];
                                    for (int k = 1; k < localPts.Count; k++)
                                    {
                                        localMin = Vector3.Min(localMin, localPts[k]);
                                        localMax = Vector3.Max(localMax, localPts[k]);
                                    }
                                    Vector3 predCenter = origin + rot * ((localMin + localMax) * 0.5f);
                                    alignShift = liveCenter - predCenter;
                                    matchedLiveMesh = s.name;
                                }
                            }
                            finally
                            {
                                UnityEngine.Object.DestroyImmediate(baked);
                            }
                            break;
                        }
                    }
                }
            }
        }

        var projected = new List<object>();
        foreach (var local in localPts)
        {
            Vector3 world = origin + rot * local + alignShift;
            var xy = WorldToScreenPixel(cam, crop, world, imgW, imgH, out bool vis);
            projected.Add(new { xy, visible = vis, world = new[] { world.x, world.y, world.z } });
        }

        // Project unit axis arrows (+X, +Y, +Z) from the centroid or specified anchor
        object axes = null;
        if (p.TryGetProperty("axis_origin", out var ao) && ao.ValueKind == JsonValueKind.Array && ao.GetArrayLength() == 3)
        {
            float scale = p.TryGetProperty("axis_length", out var al) ? al.GetSingle() : 0.08f;
            Vector3 c = origin + rot * new Vector3(ao[0].GetSingle(), ao[1].GetSingle(), ao[2].GetSingle()) + alignShift;
            axes = new
            {
                origin = WorldToScreenPixel(cam, crop, c, imgW, imgH, out _),
                x = WorldToScreenPixel(cam, crop, c + rot * (Vector3.right * scale), imgW, imgH, out _),
                y = WorldToScreenPixel(cam, crop, c + rot * (Vector3.up * scale), imgW, imgH, out _),
                z = WorldToScreenPixel(cam, crop, c + rot * (Vector3.forward * scale), imgW, imgH, out _),
            };
        }

        return new { size = new[] { (int)imgW, (int)imgH }, matched_live_mesh = matchedLiveMesh, points = projected, axes };
    }

    // ---------- Real Offscreen Exported .vrm Reload & Action Verification (VRM 1.0 & 0.0) ----------
    private static ExpressionKey ParseVrm10Key(string name)
    {
        return name.Trim().ToLowerInvariant() switch
        {
            "blink" => ExpressionKey.Blink,
            "blinkleft" or "blink_l" => ExpressionKey.BlinkLeft,
            "blinkright" or "blink_r" => ExpressionKey.BlinkRight,
            "aa" or "a" => ExpressionKey.Aa,
            "ih" or "i" => ExpressionKey.Ih,
            "ou" or "u" => ExpressionKey.Ou,
            "ee" or "e" => ExpressionKey.Ee,
            "oh" or "o" => ExpressionKey.Oh,
            "happy" or "joy" => ExpressionKey.Happy,
            "angry" => ExpressionKey.Angry,
            "sad" or "sorrow" => ExpressionKey.Sad,
            "relaxed" or "fun" => ExpressionKey.Relaxed,
            "surprised" => ExpressionKey.Surprised,
            "neutral" => ExpressionKey.Neutral,
            _ => ExpressionKey.CreateCustom(name),
        };
    }

    private static float[] SnapshotAllMorphs(GameObject root)
    {
        var list = new List<float>();
        var smrs = root.GetComponentsInChildren<SkinnedMeshRenderer>(true);
        if (smrs != null)
        {
            for (int i = 0; i < smrs.Length; i++)
            {
                var s = smrs[i];
                if (s == null || s.sharedMesh == null) continue;
                int c = s.sharedMesh.blendShapeCount;
                for (int k = 0; k < c; k++) list.Add(s.GetBlendShapeWeight(k));
            }
        }
        return list.ToArray();
    }

    internal static IEnumerator RunVerifyVrm(PendingCall call)
    {
        var p = call.Payload;
        string vrmPath = p.TryGetProperty("path", out var pv) ? pv.GetString() : null;
        if (string.IsNullOrWhiteSpace(vrmPath) || !File.Exists(vrmPath))
        {
            call.Fail($"VRM file not found: {vrmPath}");
            yield break;
        }

        int imgSize = p.TryGetProperty("size", out var sv) ? Math.Clamp(sv.GetInt32(), 256, 1024) : 512;

        Il2CppSystem.Threading.Tasks.Task<Vrm10Instance> loadTask;
        try
        {
            var caller = new ImmediateCaller().Cast<IAwaitCaller>();
            loadTask = Vrm10.LoadPathAsync(
                vrmPath,
                true,
                ControlRigGenerationOption.None,
                true,
                caller,
                null,
                null,
                null,
                Il2CppSystem.Threading.CancellationToken.None,
                null,
                null);
        }
        catch (Exception ex)
        {
            call.Fail("Vrm10.LoadPathAsync failed to start: " + ex.Message);
            yield break;
        }

        float deadline = Time.realtimeSinceStartup + 60f;
        while (!loadTask.IsCompleted && Time.realtimeSinceStartup < deadline) yield return null;

        if (!loadTask.IsCompleted || loadTask.IsFaulted || loadTask.Result == null)
        {
            call.Fail("Failed to load exported VRM from disk" + (loadTask.Exception != null ? ": " + loadTask.Exception.Message : ""));
            yield break;
        }

        Vrm10Instance vrm = loadTask.Result;
        GameObject camGo = null;
        GameObject lightGo = null;
        RenderTexture rt = null;

        try
        {
            // Isolate loaded VRM far from the live editor avatar & disable its LateUpdate auto-overwrite.
            Vector3 stagePos = new Vector3(500f, 0f, 0f);
            vrm.transform.position = stagePos;
            vrm.transform.rotation = Quaternion.identity;
            // Reconstruct spring bones at the new stage position so hair does not fly sideways after teleporting!
            try { vrm.Runtime?.SpringBone?.ReconstructSpringBone(); } catch { }
            vrm.UpdateType = Vrm10Instance.UpdateTypes.None;
            for (int f = 0; f < 3; f++) yield return null;

            vrm.TryGetBoneTransform(HumanBodyBones.Head, out var headBone);
            vrm.TryGetBoneTransform(HumanBodyBones.LeftEye, out var leftEye);
            vrm.TryGetBoneTransform(HumanBodyBones.RightEye, out var rightEye);

            Vector3 target = headBone != null ? headBone.position : (stagePos + new Vector3(0f, 1.45f, 0f));
            Vector3 forward = headBone != null ? headBone.forward : Vector3.forward;
            if (leftEye != null && rightEye != null)
            {
                target = (leftEye.position + rightEye.position) * 0.5f - new Vector3(0f, 0.025f, 0f);
                // Coordinate-frame invariant facial forward in Unity left-handed coords: Cross(rightEye - leftEye, up).
                Vector3 eyeForward = Vector3.Cross(rightEye.position - leftEye.position, Vector3.up);
                if (eyeForward.sqrMagnitude > 1e-6f) forward = eyeForward;
            }

            camGo = new GameObject("VroidLiteVerifyCam");
            var cam = camGo.AddComponent<Camera>();
            cam.clearFlags = CameraClearFlags.SolidColor;
            cam.backgroundColor = new Color(0.76f, 0.76f, 0.79f, 1f);
            cam.fieldOfView = 22f;
            cam.nearClipPlane = 0.05f;
            cam.farClipPlane = 20f;
            forward.y = 0f;
            if (forward.sqrMagnitude < 0.001f) forward = Vector3.forward;
            forward.Normalize();
            cam.transform.position = target + forward * 0.86f;
            cam.transform.LookAt(target);

            rt = new RenderTexture(imgSize, imgSize, 24, RenderTextureFormat.ARGB32) { antiAliasing = 4 };
            cam.targetTexture = rt;

            lightGo = new GameObject("VroidLiteVerifyLight");
            var light = lightGo.AddComponent<Light>();
            light.type = LightType.Directional;
            light.intensity = 0.85f;
            light.color = Color.white;
            Vector3 lightDir = (-forward + Vector3.down * 0.35f + Vector3.Cross(Vector3.up, forward) * 0.25f).normalized;
            lightGo.transform.rotation = Quaternion.LookRotation(lightDir, Vector3.up);

            Quaternion? restHead = headBone != null ? headBone.localRotation : null;
            Quaternion? restLEye = leftEye != null ? leftEye.localRotation : null;
            Quaternion? restREye = rightEye != null ? rightEye.localRotation : null;

            // Default verification sequence covering gaze, blink, single blinks, 5 vowels, happy.
            var defaultPoses = new (string name, (string k, float w)[] weights, float gy, float gp)[]
            {
                ("open", Array.Empty<(string, float)>(), 0f, 0f),
                ("half_closed", new[] { ("blink", 0.5f) }, 0f, 0f),
                ("closed", new[] { ("blink", 1f) }, 0f, 0f),
                ("blinkLeft", new[] { ("blinkLeft", 1f) }, 0f, 0f),
                ("blinkRight", new[] { ("blinkRight", 1f) }, 0f, 0f),
                ("lookLeft", Array.Empty<(string, float)>(), 25f, 0f),
                ("lookRight", Array.Empty<(string, float)>(), -25f, 0f),
                ("lookUp", Array.Empty<(string, float)>(), 0f, 20f),
                ("lookDown", Array.Empty<(string, float)>(), 0f, -20f),
                ("aa", new[] { ("aa", 1f) }, 0f, 0f),
                ("ih", new[] { ("ih", 1f) }, 0f, 0f),
                ("ou", new[] { ("ou", 1f) }, 0f, 0f),
                ("ee", new[] { ("ee", 1f) }, 0f, 0f),
                ("oh", new[] { ("oh", 1f) }, 0f, 0f),
                ("happy", new[] { ("happy", 1f) }, 0f, 0f),
            };

            var runtime = vrm.Runtime;
            float[] zeroMorphs = null;
            var frameResults = new List<object>();
            var allKeys = new[]
            {
                ExpressionKey.Blink, ExpressionKey.BlinkLeft, ExpressionKey.BlinkRight,
                ExpressionKey.Aa, ExpressionKey.Ih, ExpressionKey.Ou, ExpressionKey.Ee, ExpressionKey.Oh,
                ExpressionKey.Happy, ExpressionKey.Angry, ExpressionKey.Sad, ExpressionKey.Relaxed, ExpressionKey.Surprised,
            };

            foreach (var spec in defaultPoses)
            {
                if (headBone != null && restHead.HasValue) headBone.localRotation = restHead.Value;
                if (leftEye != null && restLEye.HasValue) leftEye.localRotation = restLEye.Value;
                if (rightEye != null && restREye.HasValue) rightEye.localRotation = restREye.Value;

                if (runtime?.Expression != null)
                {
                    foreach (var ek in allKeys) runtime.Expression.SetWeight(ek, 0f);
                    foreach (var (k, w) in spec.weights)
                    {
                        var ek = ParseVrm10Key(k);
                        if (ek != null) runtime.Expression.SetWeight(ek, w);
                    }
                    var eyeDir = new LookAtEyeDirection(spec.gy, spec.gp);
                    runtime.Expression.Process(eyeDir);
                    runtime.Expression.Apply(eyeDir);
                }
                yield return null;

                float[] curMorphs = SnapshotAllMorphs(vrm.gameObject);
                if (zeroMorphs == null) zeroMorphs = curMorphs;
                int changedMorphs = 0;
                for (int i = 0; i < Math.Min(zeroMorphs.Length, curMorphs.Length); i++)
                    if (Math.Abs(curMorphs[i] - zeroMorphs[i]) > 0.01f) changedMorphs++;

                bool eyeMoved = false;
                if (leftEye != null && restLEye.HasValue && Quaternion.Angle(leftEye.localRotation, restLEye.Value) > 0.25f) eyeMoved = true;
                if (rightEye != null && restREye.HasValue && Quaternion.Angle(rightEye.localRotation, restREye.Value) > 0.25f) eyeMoved = true;

                byte[] png = RenderCameraToPng(cam, rt, new Rect(0, 0, 1, 1));
                frameResults.Add(new
                {
                    name = spec.name,
                    changed_morphs = changedMorphs,
                    eye_bones_moved = eyeMoved,
                    passed = spec.name == "open" || changedMorphs > 0 || eyeMoved,
                    png_base64 = Convert.ToBase64String(png),
                });
            }

            call.Succeed(new
            {
                reloaded_path = vrmPath,
                has_head_bone = headBone != null,
                has_eye_bones = leftEye != null && rightEye != null,
                frame_count = frameResults.Count,
                frames = frameResults,
            });
        }
        finally
        {
            if (camGo != null) UnityEngine.Object.DestroyImmediate(camGo);
            if (lightGo != null) UnityEngine.Object.DestroyImmediate(lightGo);
            if (rt != null) { rt.Release(); UnityEngine.Object.DestroyImmediate(rt); }
            if (vrm != null && vrm.gameObject != null) UnityEngine.Object.DestroyImmediate(vrm.gameObject);
        }
    }
}
