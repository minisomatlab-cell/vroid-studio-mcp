using System;
using System.Collections.Generic;
using System.Text.Json;
using UnityEngine;
using Obj = UnityEngine.Object;

namespace VroidLiteCodexCompanion;
internal static class Geometry
{
    sealed class Surface
    {
        internal SkinnedMeshRenderer Renderer;
        internal Mesh Topology;
        internal Vector3[] World;
        internal Vector2[] UV;
        internal Material[] Materials;
        internal readonly Dictionary<int, int[]> Triangles = new();
        internal Surface(SkinnedMeshRenderer r)
        {
            Renderer = r;
            Topology = r.sharedMesh;
            Materials = r.sharedMaterials;
            var skin = new Mesh();
            try
            {
                r.BakeMesh(skin);
                World = skin.vertices;
            }
            finally
            {
                Obj.Destroy(skin);
            }

            var matrix = r.localToWorldMatrix;
            for (int i = 0; i < World.Length; i++)
                World[i] = matrix.MultiplyPoint3x4(World[i]);
            UV = Topology.uv;
        }

        internal int[] Indices(int s)
        {
            if (!Triangles.TryGetValue(s, out var ids))
                Triangles[s] = ids = Topology.GetTriangles(s);
            return ids;
        }
    }

    static Vector2 P(Vector3 p)
    {
        var a = StudioFrame.Pixel(p);
        return new Vector2(a[0], a[1]);
    }

    static string Slot(string name)
    {
        name = name.ToLowerInvariant();
        foreach (var pair in new[]
        {
            ("eyehighlight", "highlight"),
            ("eyeiris", "iris"),
            ("eyewhite", "white"),
            ("eyeline", "liner"),
            ("eyelash", "lash"),
            ("facemouth", "mouth"),
            ("facebrow", "brow"),
            ("face_", "skin")
        }

        )
            if (name.Contains(pair.Item1))
                return pair.Item2;
        return name;
    }

    static void Landmarks(Surface f, Dictionary<string, float[]> marks)
    {
        var groups = new Dictionary<string, List<Vector2>>();
        var skinWorld = new List<Vector3>();
        for (int s = 0; s < f.Materials.Length && s < f.Topology.subMeshCount; s++)
        {
            var key = Slot(f.Materials[s].name);
            if (!groups.TryGetValue(key, out var pts))
                groups[key] = pts = new();
            foreach (int i in new HashSet<int>(f.Indices(s)))
            {
                pts.Add(P(f.World[i]));
                if (key == "skin")
                    skinWorld.Add(f.World[i]);
            }
        }

        Vector2 Extreme(List<Vector2> points, Func<Vector2, float> score)
        {
            Vector2 best = points[0];
            float max = score(best);
            foreach (var p in points)
            {
                float x = score(p);
                if (x > max)
                {
                    max = x;
                    best = p;
                }
            }

            return best;
        }

        if (!groups.TryGetValue("iris", out var irises) || !groups.ContainsKey("white"))
            return;
        float mid = (Extreme(irises, p => p.x).x + Extreme(irises, p => -p.x).x) / 2;
        foreach (var side in new[]
        {
            "l",
            "r"
        }

        )
        {
            List<Vector2> Half(string key) => groups[key].FindAll(p => side == "l" ? p.x < mid : p.x >= mid);
            var ir = Half("iris");
            var wh = Half("white");
            if (ir.Count == 0 || wh.Count == 0)
                continue;
            var pupil = new Vector2((Extreme(ir, p => p.x).x + Extreme(ir, p => -p.x).x) / 2, (Extreme(ir, p => p.y).y + Extreme(ir, p => -p.y).y) / 2);
            marks["pupil_" + side] = StudioFrame.XY(pupil);
            marks["outer_" + side] = StudioFrame.XY(Extreme(wh, p => side == "l" ? -p.x : p.x));
            marks["inner_" + side] = StudioFrame.XY(Extreme(wh, p => side == "l" ? p.x : -p.x));
            marks["upper_" + side] = StudioFrame.XY(Extreme(wh, p => -p.y));
            marks["lower_" + side] = StudioFrame.XY(Extreme(wh, p => p.y));
        }

        if (!groups.TryGetValue("mouth", out var mouth) || mouth.Count == 0 || skinWorld.Count == 0)
            return;
        var lipL = Extreme(mouth, p => -p.x);
        var lipR = Extreme(mouth, p => p.x);
        marks["mouth_l"] = StudioFrame.XY(lipL);
        marks["mouth_r"] = StudioFrame.XY(lipR);
        var low = Extreme(groups["skin"], p => p.y - .2f * Math.Abs(p.x - mid));
        marks["chin"] = StudioFrame.XY(low);
        float eyeY = marks.ContainsKey("pupil_l") ? marks["pupil_l"][1] : (lipL.y + lipR.y) / 2;
        foreach (var fraction in new[]
        {
            .40f,
            .65f,
            .84f
        }

        )
        {
            float y = eyeY + (low.y - eyeY) * fraction;
            float left = float.PositiveInfinity, right = float.NegativeInfinity;
            for (int s = 0; s < f.Materials.Length; s++)
                if (Slot(f.Materials[s].name) == "skin")
                {
                    var ids = f.Indices(s);
                    var proj = new Vector2[f.World.Length];
                    for (int i = 0; i < proj.Length; i++)
                        proj[i] = P(f.World[i]);
                    for (int i = 0; i < ids.Length; i += 3)
                        for (int j = 0; j < 3; j++)
                        {
                            var a = proj[ids[i + j]];
                            var b = proj[ids[i + (j + 1) % 3]];
                            if ((a.y < y) == (b.y < y))
                                continue;
                            float x = a.x + (b.x - a.x) * (y - a.y) / (b.y - a.y);
                            left = Math.Min(left, x);
                            right = Math.Max(right, x);
                        }
                }

            if (left <= right)
            {
                string id = "face_" + (int)Math.Round(100 * fraction);
                marks[id + "_l"] = new[]
                {
                    left,
                    y
                };
                marks[id + "_r"] = new[]
                {
                    right,
                    y
                };
            }
        }
    }

    static void Apertures(Surface f, Dictionary<string, float[]> marks)
    {
        // Match the cutouts in the skin mesh. The white-of-eye mesh extends behind the lids.
        var canonical = new Dictionary<(int, int, int), int>();
        var ids = new int[f.World.Length];
        for (int i = 0; i < ids.Length; i++)
        {
            var p = f.World[i];
            var key = ((int)Math.Round(p.x * 100000), (int)Math.Round(p.y * 100000), (int)Math.Round(p.z * 100000));
            if (!canonical.TryGetValue(key, out ids[i]))
                canonical[key] = ids[i] = i;
        }

        var count = new Dictionary<(int, int), int>();
        for (int s = 0; s < f.Materials.Length; s++)
            if (Slot(f.Materials[s].name) == "skin")
            {
                var ts = f.Indices(s);
                for (int i = 0; i < ts.Length; i += 3)
                    for (int j = 0; j < 3; j++)
                    {
                        int a = ids[ts[i + j]], b = ids[ts[i + (j + 1) % 3]];
                        if (a == b)
                            continue;
                        var key = (Math.Min(a, b), Math.Max(a, b));
                        count.TryGetValue(key, out int n);
                        count[key] = n + 1;
                    }
            }

        var graph = new Dictionary<int, List<int>>();
        void Link(int a, int b)
        {
            if (!graph.TryGetValue(a, out var list))
                graph[a] = list = new List<int>();
            list.Add(b);
        }

        foreach (var e in count)
            if (e.Value == 1)
            {
                Link(e.Key.Item1, e.Key.Item2);
                Link(e.Key.Item2, e.Key.Item1);
            }

        var seen = new HashSet<int>();
        foreach (int id in graph.Keys)
        {
            if (!seen.Add(id))
                continue;
            var next = new Stack<int>();
            next.Push(id);
            var pts = new List<Vector2>();
            while (next.Count > 0)
            {
                int i = next.Pop();
                pts.Add(P(f.World[i]));
                foreach (int j in graph[i])
                    if (seen.Add(j))
                        next.Push(j);
            }

            if (pts.Count < 4)
                continue;
            Vector2 l = pts[0], r = l, u = l, b = l;
            foreach (var p in pts)
            {
                if (p.x < l.x)
                    l = p;
                if (p.x > r.x)
                    r = p;
                if (p.y < u.y)
                    u = p;
                if (p.y > b.y)
                    b = p;
            }

            foreach (string side in new[]
            {
                "l",
                "r"
            }

            )
            {
                var eye = marks["pupil_" + side];
                float width = Math.Abs(marks["outer_" + side][0] - marks["inner_" + side][0]);
                if (eye[0] < l.x || eye[0] > r.x || eye[1] < u.y || eye[1] > b.y || r.x - l.x > width * 1.35f || r.x - l.x < width * .45f)
                    continue;
                marks["outer_" + side] = StudioFrame.XY(side == "l" ? l : r);
                marks["inner_" + side] = StudioFrame.XY(side == "l" ? r : l);
                marks["upper_" + side] = StudioFrame.XY(u);
                marks["lower_" + side] = StudioFrame.XY(b);
            }

            var ml = marks["mouth_l"];
            var mr = marks["mouth_r"];
            float mx = (ml[0] + mr[0]) / 2, my = (ml[1] + mr[1]) / 2;
            if (l.x < mx && r.x > mx && Math.Abs((b.y + u.y) / 2 - my) < Math.Abs(mr[0] - ml[0]) * .13f && r.x - l.x < Math.Abs(mr[0] - ml[0]) * 1.3f)
            {
                marks["mouth_l"] = StudioFrame.XY(l);
                marks["mouth_r"] = StudioFrame.XY(r);
            }
        }
    }

    static bool Triangle(Ray ray, Vector3 a, Vector3 b, Vector3 c, out float t, out Vector3 weights)
    {
        t = 0;
        weights = Vector3.zero;
        var ab = b - a;
        var ac = c - a;
        var h = Vector3.Cross(ray.direction, ac);
        float det = Vector3.Dot(ab, h);
        if (Math.Abs(det) < 1e-10f)
            return false;
        float inv = 1 / det;
        var s = ray.origin - a;
        float u = inv * Vector3.Dot(s, h);
        if (u < 0 || u > 1)
            return false;
        var q = Vector3.Cross(s, ab);
        float v = inv * Vector3.Dot(ray.direction, q);
        if (v < 0 || u + v > 1)
            return false;
        t = inv * Vector3.Dot(ac, q);
        weights = new Vector3(1 - u - v, u, v);
        return t > 0;
    }

    static float Alpha(Material mat, Vector2 uv)
    {
        var tex = mat.mainTexture;
        if (!tex)
            return 1;
        if (tex.TryCast<Texture2D>()is Texture2D t && t.isReadable)
            return t.GetPixelBilinear(uv.x, uv.y).a;
        var prev = RenderTexture.active;
        var rt = RenderTexture.GetTemporary(1, 1, 0, RenderTextureFormat.ARGB32);
        var pixel = new Texture2D(1, 1, TextureFormat.RGBA32, false);
        try
        {
            Graphics.Blit(tex, rt, Vector2.zero, uv);
            RenderTexture.active = rt;
            pixel.ReadPixels(new Rect(0, 0, 1, 1), 0, 0);
            return pixel.GetPixel(0, 0).a;
        }
        finally
        {
            RenderTexture.active = prev;
            RenderTexture.ReleaseTemporary(rt);
            Obj.Destroy(pixel);
        }
    }

    internal static object Analyze(SkinnedMeshRenderer[] rows, JsonElement p)
    {
        var surfaces = new Dictionary<int, Surface>();
        Surface Get(SkinnedMeshRenderer r)
        {
            if (!surfaces.TryGetValue(r.GetInstanceID(), out var s))
                surfaces[r.GetInstanceID()] = s = new Surface(r);
            return s;
        }

        var marks = new Dictionary<string, float[]>();
        if (J.Flag(p, "marks"))
        {
            var face = Get(StudioFrame.Face(rows));
            Landmarks(face, marks);
            if (marks.ContainsKey("mouth_l") && marks.ContainsKey("pupil_r") && marks.ContainsKey("pupil_l"))
                Apertures(face, marks);
        }

        var picks = new List<object>();
        if (p.TryGetProperty("points", out var points))
            foreach (var xy in points.EnumerateArray())
            {
                float x = xy[0].GetSingle(), y = xy[1].GetSingle();
                var ray = StudioFrame.Lens.ViewportPointToRay(new Vector3((x + .5f) / StudioFrame.Size, 1 - (y + .5f) / StudioFrame.Size, 0));
                var hits = new List<(float t, Surface f, int sub, int a, int b, int c, Vector3 bary, Vector2 uv)>();
                foreach (var r in rows)
                {
                    if (!r.bounds.IntersectRay(ray))
                        continue;
                    var f = Get(r);
                    for (int s = 0; s < f.Topology.subMeshCount && s < f.Materials.Length; s++)
                    {
                        var ix = f.Indices(s);
                        for (int n = 0; n < ix.Length; n += 3)
                        {
                            int a = ix[n], b = ix[n + 1], c = ix[n + 2];
                            if (!Triangle(ray, f.World[a], f.World[b], f.World[c], out var dist, out var wt))
                                continue;
                            if (f.UV.Length <= Math.Max(a, Math.Max(b, c)))
                                continue;
                            hits.Add((dist, f, s, a, b, c, wt, f.UV[a] * wt.x + f.UV[b] * wt.y + f.UV[c] * wt.z));
                        }
                    }
                }

                hits.Sort((a, b) => a.t.CompareTo(b.t));
                object result = null;
                foreach (var h in hits)
                {
                    var mat = h.f.Materials[h.sub];
                    var uv = Vector2.Scale(h.uv, mat.mainTextureScale) + mat.mainTextureOffset;
                    if (Alpha(mat, uv) < .08f)
                        continue;
                    result = new
                    {
                        xy = new[]
                        {
                            x,
                            y
                        },
                        renderer = h.f.Renderer.name,
                        material = mat.name,
                        submesh = h.sub,
                        uv = StudioFrame.XY(uv),
                        slot = Slot(mat.name),
                        anchor = new
                        {
                            renderer = h.f.Renderer.name,
                            submesh = h.sub,
                            indices = new[]
                            {
                                h.a,
                                h.b,
                                h.c
                            },
                            bary = StudioFrame.XYZ(h.bary),
                            uv = StudioFrame.XY(h.uv),
                            vertices = h.f.World.Length
                        }
                    };
                    break;
                }

                picks.Add(result);
            }

        var resolved_anchors = new List<string>();
        if (p.TryGetProperty("anchors", out var anchors))
            foreach (var entry in anchors.EnumerateObject())
            {
                var a = entry.Value;
                var r = Array.Find(rows, v => v.name == J.Str(a, "renderer"));
                if (!r)
                    continue;
                var f = Get(r);
                var ind = a.GetProperty("indices");
                var b = J.Vec(a, "bary");
                var uv = a.GetProperty("uv");
                var target = new Vector2(uv[0].GetSingle(), uv[1].GetSingle());
                int i = ind[0].GetInt32(), j = ind[1].GetInt32(), k = ind[2].GetInt32(), sub = a.GetProperty("submesh").GetInt32();
                bool match = (f.World.Length == a.GetProperty("vertices").GetInt32() && (f.UV[i] * b.x + f.UV[j] * b.y + f.UV[k] * b.z - target).sqrMagnitude < 1e-8f);
                if (!match && sub < f.Topology.subMeshCount)
                {
                    var ids = f.Indices(sub);
                    for (int n = 0; n < ids.Length; n += 3)
                    {
                        i = ids[n];
                        j = ids[n + 1];
                        k = ids[n + 2];
                        var u = f.UV[j] - f.UV[i];
                        var v = f.UV[k] - f.UV[i];
                        var w = target - f.UV[i];
                        float det = u.x * v.y - u.y * v.x;
                        if (Math.Abs(det) < 1e-10f)
                            continue;
                        b.y = (w.x * v.y - w.y * v.x) / det;
                        b.z = (u.x * w.y - u.y * w.x) / det;
                        b.x = 1 - b.y - b.z;
                        if (Math.Min(b.x, Math.Min(b.y, b.z)) >= -1e-5f)
                        {
                            match = true;
                            break;
                        }
                    }
                }

                if (match)
                {
                    marks[entry.Name] = StudioFrame.Pixel(f.World[i] * b.x + f.World[j] * b.y + f.World[k] * b.z);
                    resolved_anchors.Add(entry.Name);
                }
            }

        return new
        {
            marks,
            picks,
            resolved_anchors
        };
    }
}
