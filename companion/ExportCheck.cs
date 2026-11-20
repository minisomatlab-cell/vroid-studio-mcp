using System;
using System.Collections.Generic;
using UnityEngine;
using UniVRM10;
using UniGLTF;
using Obj = UnityEngine.Object;

namespace VroidLiteCodexCompanion;
internal static class ExportCheck
{
    static Vector3[] Vertices(SkinnedMeshRenderer r)
    {
        var mesh = new Mesh();
        try
        {
            r.BakeMesh(mesh);
            Vector3[] vertices = mesh.vertices;
            var m = r.localToWorldMatrix;
            for (int i = 0; i < vertices.Length; i++)
                vertices[i] = m.MultiplyPoint3x4(vertices[i]);
            return vertices;
        }
        finally
        {
            Obj.Destroy(mesh);
        }
    }

    static int[] ChangedRegion(SkinnedMeshRenderer[] rows, Dictionary<int, Vector3[]> neutral, bool baseline)
    {
        float x0 = float.PositiveInfinity, y0 = x0, x1 = float.NegativeInfinity, y1 = x1;
        foreach (var r in rows)
        {
            if (r.sharedMesh.blendShapeCount == 0)
                continue;
            var vertices = Vertices(r);
            int id = r.GetInstanceID();
            if (baseline)
            {
                neutral[id] = vertices;
                continue;
            }

            var old = neutral[id];
            for (int i = 0; i < vertices.Length; i++)
            {
                if ((vertices[i] - old[i]).sqrMagnitude < 1e-9f)
                    continue;
                var a = StudioFrame.Pixel(old[i]);
                var b = StudioFrame.Pixel(vertices[i]);
                x0 = Math.Min(x0, Math.Min(a[0], b[0]));
                x1 = Math.Max(x1, Math.Max(a[0], b[0]));
                y0 = Math.Min(y0, Math.Min(a[1], b[1]));
                y1 = Math.Max(y1, Math.Max(a[1], b[1]));
            }
        }

        if (x0 > x1)
            return null;
        return new[]
        {
            Math.Clamp((int)Math.Floor(x0) - 3, 0, StudioFrame.Size - 1),
            Math.Clamp((int)Math.Floor(y0) - 3, 0, StudioFrame.Size - 1),
            Math.Clamp((int)Math.Ceiling(x1) + 4, 1, StudioFrame.Size),
            Math.Clamp((int)Math.Ceiling(y1) + 4, 1, StudioFrame.Size)
        };
    }

    internal static object Test(string path)
    {
        var job = Vrm10.LoadPathAsync(path, true, ControlRigGenerationOption.None, true, new ImmediateCaller().Cast<IAwaitCaller>(), null, null, null, Il2CppSystem.Threading.CancellationToken.None, null, null);
        if (!job.IsCompleted || job.IsFaulted)
            throw new InvalidOperationException(job.Exception?.ToString() ?? "UniVRM importer did not complete synchronously");
        var instance = job.Result;
        if (!instance)
            throw new InvalidOperationException("UniVRM did not load an avatar");
        if (!StudioFrame.Lens)
            StudioFrame.Lock(640);
        var lens = StudioFrame.Lens;
        var oldPos = lens.transform.position;
        var oldRot = lens.transform.rotation;
        var oldSize = lens.orthographicSize;
        bool ortho = lens.orthographic;
        try
        {
            foreach (var t in instance.gameObject.GetComponentsInChildren<Transform>(true))
                t.gameObject.layer = StudioFrame.ImportLayer;
            instance.UpdateType = Vrm10Instance.UpdateTypes.None;
            var avatar = instance.GetComponent<Animator>();
            var head = avatar.GetBoneTransform(HumanBodyBones.Head);
            var le = avatar.GetBoneTransform(HumanBodyBones.LeftEye);
            var re = avatar.GetBoneTransform(HumanBodyBones.RightEye);
            var center = le && re ? (le.position + re.position) * .5f : head.position + .08f * Vector3.up;
            var forward = instance.transform.forward;
            lens.transform.position = center + forward;
            lens.transform.rotation = Quaternion.LookRotation(-forward, instance.transform.up);
            lens.orthographic = true;
            lens.orthographicSize = .18f;
            var eyes = le && re ? new[]
            {
                StudioFrame.Pixel(le.position),
                StudioFrame.Pixel(re.position)
            }

            : null;
            var rows = new List<object>();
            var neutralSkin = new Dictionary<int, Vector3[]>();
            var renderers = instance.GetComponentsInChildren<SkinnedMeshRenderer>(true);
            var runtime = instance.Runtime;
            var restL = le ? le.localRotation : Quaternion.identity;
            var restR = re ? re.localRotation : Quaternion.identity;
            foreach (var name in new[]
            {
                "neutral",
                "gaze",
                "blink",
                "aa",
                "ih",
                "ou",
                "ee",
                "oh"
            }

            )
            {
                foreach (var expr in new[]
                {
                    ExpressionPreset.blink,
                    ExpressionPreset.aa,
                    ExpressionPreset.ih,
                    ExpressionPreset.ou,
                    ExpressionPreset.ee,
                    ExpressionPreset.oh
                }

                )
                    runtime.Expression.SetWeight(ExpressionKey.CreateFromPreset(expr), name == expr.ToString() ? 1 : 0);
                var input = new LookAtInput();
                input.YawPitch = new Il2CppSystem.Nullable<LookAtEyeDirection>(new LookAtEyeDirection(name == "gaze" ? 20 : 0, 0));
                runtime.LookAt.LookAtInput = input;
                runtime.Process();
                if (name == "neutral")
                {
                    if (le)
                        restL = le.localRotation;
                    if (re)
                        restR = re.localRotation;
                }

                var weights = new Dictionary<string, float>();
                foreach (var r in renderers)
                    for (int i = 0; i < r.sharedMesh.blendShapeCount; i++)
                    {
                        float weight = r.GetBlendShapeWeight(i);
                        if (Math.Abs(weight) > .05f)
                            weights[r.name + "/" + r.sharedMesh.GetBlendShapeName(i)] = weight;
                    }

                var region = ChangedRegion(renderers, neutralSkin, name == "neutral");
                rows.Add(new { name, weights, deformation_rect = region, left_eye_deg = le ? Quaternion.Angle(restL, le.localRotation) : 0, right_eye_deg = re ? Quaternion.Angle(restR, re.localRotation) : 0, png = StudioFrame.RenderPose(renderers) });
            }

            return new
            {
                loaded_path = path,
                loader = "UniVRM Vrm10.LoadPathAsync (0.x migration enabled)",
                frames = rows,
                eyes
            };
        }
        finally
        {
            lens.orthographic = ortho;
            lens.orthographicSize = oldSize;
            lens.transform.SetPositionAndRotation(oldPos, oldRot);
            instance.gameObject.SetActive(false);
            Obj.Destroy(instance.gameObject);
        }
    }
}
