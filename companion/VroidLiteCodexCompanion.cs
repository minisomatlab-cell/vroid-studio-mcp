// Lightweight in-process companion for vroid-mcp-lite (VRoid Studio 2.16.0, BepInEx 6 IL2CPP).
// Dormant unless launched with `-vroidLiteCodexPort <port>`, so it never interferes with other setups.
using System;
using System.Collections;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Threading;
using BepInEx;
using BepInEx.Unity.IL2CPP;
using HarmonyLib;
using Il2CppInterop.Runtime;
using Il2CppInterop.Runtime.InteropTypes.Arrays;
using UnityEngine;
using VRM;
using UniVRM10;
using VRoid.Studio.Dialog.ViewModel;
using VRoid.Studio.ModelPresetsSelector;
using VRoidStudio.Exporter;
using VRoidStudio.GUI.AvatarEditor;
using VRoidStudio.GUI.AvatarEditor.PhotoBooth;
using VRoidStudio.PhotoBooth;
using EditRootVm = VRoid.Studio.EditRootScreen.ViewModel;
using VrmExportScreenVm = VRoid.Studio.VRMExportScreen.ViewModel;
using OptionVm = VRoid.Studio.ModelPresetsSelector.IOptionViewModel;
using OptionCollection = Il2CppSystem.Collections.Generic.IReadOnlyCollection<VRoid.Studio.ModelPresetsSelector.IOptionViewModel>;

namespace VroidLiteCodexCompanion;

[BepInPlugin("local.vroidlitecodex.companion", "VRoid MCP Lite Codex Companion", "2.0.0")]
[BepInDependency("com.kokokoshka.vroidstudiomcp")]
public sealed class LitePlugin : BasePlugin
{
    public override void Load()
    {
        string[] args = Environment.GetCommandLineArgs();
        int idx = Array.IndexOf(args, "-vroidLiteCodexPort");
        if (idx < 0 || idx + 1 >= args.Length || !int.TryParse(args[idx + 1], out int port) || port <= 0 || port > 65535)
            return;

        Profile.Install(args);
        LiteHooks.Install();
        LiteHost.Start(port);
        AddComponent<LiteDriver>();
    }
}

internal static class LiteHooks
{
    internal static EditRootVm ActiveEditRoot;
    internal static VrmExportScreenVm ActiveExportScreen;

    private static int? _templateIndex;
    private static string _templateResult;

    internal static void Install()
    {
        var harmony = new Harmony("local.vroidlitecodex.companion");

        // 1. Capture active EditRootScreen.ViewModel for native Undo/Redo and EnterToVRMExport.
        var editActivate = typeof(EditRootVm).GetMethod("OnScreenActivate", BindingFlags.Public | BindingFlags.Instance);
        if (editActivate != null)
            harmony.Patch(editActivate, postfix: new HarmonyMethod(typeof(LiteHooks), nameof(OnEditRootActivate)));

        // 2. Capture active VRMExportScreen.ViewModel so we can PopScreen() cleanly after direct export.
        var exportActivate = typeof(VrmExportScreenVm).GetMethod("OnScreenActivate", BindingFlags.Public | BindingFlags.Instance);
        if (exportActivate != null)
            harmony.Patch(exportActivate, postfix: new HarmonyMethod(typeof(LiteHooks), nameof(OnExportScreenActivate)));

        var exportDeactivate = typeof(VrmExportScreenVm).GetMethod("OnScreenDeactivate", BindingFlags.Public | BindingFlags.Instance);
        if (exportDeactivate != null)
            harmony.Patch(exportDeactivate, postfix: new HarmonyMethod(typeof(LiteHooks), nameof(OnExportScreenDeactivate)));

        // 3. Studio 2.16.0 compatibility: upstream v1.1.0 EnumerateList misses CustomItemOptions (Option[]).
        var enumList = typeof(VroidStudioMcp.Interop).GetMethod("EnumerateList");
        if (enumList != null)
            harmony.Patch(enumList, prefix: new HarmonyMethod(typeof(LiteHooks), nameof(ReadCustomOptions)));

        // 4. Auto-pick Outfit base template dialog during create_custom_preset.
        var showDialog = typeof(DialogProviderViewModel).GetMethod("Show", new[] { typeof(DialogViewModelBase) });
        if (showDialog != null)
            harmony.Patch(showDialog, postfix: new HarmonyMethod(typeof(LiteHooks), nameof(ChooseClothingTemplate)));
    }

    private static void OnEditRootActivate(EditRootVm __instance) => ActiveEditRoot = __instance;
    private static void OnExportScreenActivate(VrmExportScreenVm __instance) => ActiveExportScreen = __instance;
    private static void OnExportScreenDeactivate(VrmExportScreenVm __instance)
    {
        if (ReferenceEquals(ActiveExportScreen, __instance)) ActiveExportScreen = null;
    }

    private static bool ReadCustomOptions(object o, ref List<object> __result)
    {
        if (o is not OptionCollection collection || VroidStudioMcp.Interop.TypeName(o) != typeof(OptionVm).FullName + "[]")
            return true;
        var array = new Il2CppReferenceArray<OptionVm>(collection.Pointer);
        var items = new List<object>(array.Length);
        for (int i = 0; i < array.Length; i++) items.Add(array[i]);
        __result = items;
        return false;
    }

    internal static string BeginTemplate(int index)
    {
        if (index < 0) throw new ArgumentOutOfRangeException(nameof(index));
        _templateIndex = index;
        _templateResult = null;
        return "ready";
    }

    internal static string EndTemplate()
    {
        _templateIndex = null;
        return _templateResult ?? "{}";
    }

    private static void ChooseClothingTemplate(DialogProviderViewModel __instance, DialogViewModelBase __0)
    {
        if (!_templateIndex.HasValue || __0 == null) return;
        var dialog = __0.TryCast<AddClothingCustomItemDialogViewModel>();
        if (dialog == null) return;
        int index = _templateIndex.Value;
        _templateIndex = null;
        var names = new List<string>();
        try
        {
            var categories = dialog._categories;
            for (int i = 0; i < categories.Count; i++)
            {
                var cat = categories[i];
                if (cat.TransferableGroupType != dialog._targetTransferableGroupType) continue;
                var presets = cat._presets;
                for (int j = 0; j < presets.Length; j++)
                    names.Add(presets[j].TranslatedTemplateName ?? presets[j].TranslatedDisplayName);
                if (index >= presets.Length) break;
                presets[index].Select();
                _templateResult = JsonSerializer.Serialize(new { selected = true, index, name = names[index], count = names.Count });
                return;
            }
            _templateResult = JsonSerializer.Serialize(new { selected = false, index, options = names });
        }
        catch (Exception e)
        {
            _templateResult = JsonSerializer.Serialize(new { selected = false, index, error = e.Message });
        }
        __instance.Dismiss();
    }
}

internal sealed class PendingCall
{
    public string Action;
    public JsonElement Payload;
    public readonly ManualResetEventSlim Done = new(false);
    public bool Ok;
    public string BodyJson;
    public string Error;

    public void Succeed(object data)
    {
        Ok = true;
        BodyJson = JsonSerializer.Serialize(new { ok = true, result = data });
        Done.Set();
    }

    public void Fail(string message)
    {
        Ok = false;
        Error = message;
        BodyJson = JsonSerializer.Serialize(new { ok = false, error = message });
        Done.Set();
    }
}

internal static class LiteHost
{
    internal static readonly ConcurrentQueue<PendingCall> Queue = new();
    private static HttpListener _listener;
    private static volatile bool _running;

    internal static void Start(int port)
    {
        _listener = new HttpListener();
        _listener.Prefixes.Add($"http://127.0.0.1:{port}/");
        _listener.IgnoreWriteExceptions = true;
        _listener.Start();
        _running = true;
        var thread = new Thread(AcceptLoop) { IsBackground = true, Name = "VroidLiteCodexCompanionHttp" };
        thread.Start();
    }

    private static void AcceptLoop()
    {
        while (_running)
        {
            HttpListenerContext ctx;
            try { ctx = _listener.GetContext(); }
            catch { if (!_running) break; continue; }
            new Thread(() => Handle(ctx)) { IsBackground = true }.Start();
        }
    }

    private static void Handle(HttpListenerContext ctx)
    {
        var resp = ctx.Response;
        try
        {
            resp.KeepAlive = false;
            var remote = ctx.Request.RemoteEndPoint?.Address;
            if (remote != null && !IPAddress.IsLoopback(remote))
            {
                resp.StatusCode = 403;
                resp.ContentLength64 = 0;
                resp.Close();
                return;
            }

            string path = (ctx.Request.Url?.AbsolutePath ?? "/").Trim('/').ToLowerInvariant();
            if (path == "health")
            {
                WriteJson(resp, 200, JsonSerializer.Serialize(new { ok = true, companion = "vroid-lite-codex", version = "2.0.0", profile=Profile.Home }));
                return;
            }

            string raw = "";
            if (ctx.Request.HasEntityBody)
            {
                using var reader = new StreamReader(ctx.Request.InputStream, Encoding.UTF8);
                raw = reader.ReadToEnd();
            }

            using var doc = string.IsNullOrWhiteSpace(raw) ? JsonDocument.Parse("{}") : JsonDocument.Parse(raw);
            var call = new PendingCall { Action = path, Payload = doc.RootElement.Clone() };
            Queue.Enqueue(call);

            int timeoutMs = path == "export_vrm" ? 240_000 : 20_000;
            if (!call.Done.Wait(timeoutMs))
            {
                WriteJson(resp, 504, JsonSerializer.Serialize(new { ok = false, error = $"timeout waiting for {path}" }));
                return;
            }
            WriteJson(resp, call.Ok ? 200 : 400, call.BodyJson);
        }
        catch (Exception ex)
        {
            WriteJson(resp, 500, JsonSerializer.Serialize(new { ok = false, error = ex.Message }));
        }
    }

    private static void WriteJson(HttpListenerResponse resp, int status, string json)
    {
        var bytes = Encoding.UTF8.GetBytes(json);
        resp.StatusCode = status;
        resp.ContentType = "application/json; charset=utf-8";
        resp.ContentLength64 = bytes.Length;
        resp.OutputStream.Write(bytes, 0, bytes.Length);
        resp.Close();
    }
}

public sealed class LiteDriver : MonoBehaviour
{
    public LiteDriver(IntPtr ptr) : base(ptr) { }

    private IEnumerator _activeJob;
    private int _lastFrame = -1;

    public void Update()
    {
        if (Time.frameCount == _lastFrame) return;
        _lastFrame = Time.frameCount;

        if (_activeJob != null)
        {
            try
            {
                if (!_activeJob.MoveNext()) _activeJob = null;
            }
            catch (Exception)
            {
                _activeJob = null;
            }
            return;
        }

        if (!LiteHost.Queue.TryDequeue(out var call)) return;

        try
        {
            if (call.Action == "export_vrm")
            {
                _activeJob = RunExportVrm(call);
                if (!_activeJob.MoveNext()) _activeJob = null;
                return;
            }
            DispatchSync(call);
        }
        catch (Exception ex)
        {
            call.Fail(ex.GetBaseException().Message.Split(new[]{"--- BEGIN", "--- END"},StringSplitOptions.None)[0].Trim());
        }
    }

    private static void DispatchSync(PendingCall call)
    {
        var p = call.Payload;
        switch (call.Action)
        {
            case "lock": StudioFrame.Lock((int)J.Num(p,"size",640)); call.Succeed(StudioFrame.CameraInfo()); return;
            case "freeze": StudioFrame.Freeze(); call.Succeed(true); return;
            case "forget": StudioFrame.Forget(); call.Succeed(true); return;
            case "frame": call.Succeed(StudioFrame.Frame(p)); return;
            case "tab": call.Succeed(Sliders.Tab(p)); return;
            case "set_sliders": call.Succeed(Sliders.Set(p)); return;
            case "categories": call.Succeed(Sliders.CategoriesFor(J.Str(p,"section")));return;
            case "values": call.Succeed(EditorData.Values()); return;
            case "layer_png": call.Succeed(EditorData.ReadLayer(p)); return;
            case "layer_change": call.Succeed(EditorData.ChangeLayer(p));return;
            case "layers": call.Succeed(EditorData.Layers()); return;
            case "layer_alpha": call.Succeed(EditorData.LayerAlpha(p));return;
            case "paint": call.Succeed(EditorData.Paint(p)); return;
            case "accessories": LiteHooks.ActiveEditRoot.EditMode=VRoid.Studio.EditRootScreen.EditMode.AccessoryEditor; call.Succeed(true);return;
            case "items": call.Succeed(EditorData.Items()); return;
            case "select_item": EditorData.SelectItem(J.Str(p,"id"),J.Str(p,"category"));call.Succeed(true);return;
            case "item_mesh": call.Succeed(EditorData.ItemMeshes(J.Str(p,"id"))); return;
            case "move": call.Succeed(EditorData.Move(p)); return;
            case "vrm_check": call.Succeed(ExportCheck.Test(J.Str(p,"path"))); return;
            case "selection": call.Succeed(new { section=LiteHooks.ActiveEditRoot?.EditMode.ToString(), path=LiteHooks.ActiveEditRoot?.CurrentFile?.model?.path, category=EditorData.Category(), unsaved=LiteHooks.ActiveEditRoot?._mainActionHandler?.IsUnSaved }); return;
            case "quality":
            {
                float scale = p.TryGetProperty("render_scale", out var s) ? s.GetSingle() : 1f;
                int msaa = p.TryGetProperty("msaa_samples", out var m) ? m.GetInt32() : 2;
                if (!(scale >= 1f && scale <= 4f) || (msaa != 0 && msaa != 1 && msaa != 2 && msaa != 4 && msaa != 8))
                    throw new ArgumentOutOfRangeException("quality", "render_scale 1..4, msaa_samples 0/1/2/4/8");
                var ctx = new VroidStudioMcp.CommandDispatcher.Context { Args = new[] { scale.ToString(CultureInfo.InvariantCulture) } };
                RunEnum(VroidStudioMcp.RenderHandlers.Scale(ctx));
                if (ctx.Error != null) throw new InvalidOperationException(ctx.Error);
                ctx.Args = new[] { msaa.ToString(CultureInfo.InvariantCulture) };
                RunEnum(VroidStudioMcp.RenderHandlers.Msaa(ctx));
                if (ctx.Error != null) throw new InvalidOperationException(ctx.Error);
                StudioFrame.Samples=msaa;
                call.Succeed(new { render_scale = scale, msaa_samples = msaa });
                return;
            }
            case "render_target":
            {
                var rt = VroidStudioMcp.Screenshot.ResolvePreviewRT();
                if (rt == null) throw new InvalidOperationException("no active preview render target");
                call.Succeed(new { width = rt.width, height = rt.height, aa = rt.antiAliasing });
                return;
            }
            case "history":
            {
                var edit = LiteHooks.ActiveEditRoot;
                if (edit == null) throw new InvalidOperationException("no active edit session");
                call.Succeed(new { can_undo = edit.GetCanUndo(), can_redo = edit.GetCanRedo(), depth=EditorData.Ctx.historyManager.undoStack.Count });
                return;
            }
            case "undo":
            {
                var edit = LiteHooks.ActiveEditRoot;
                if (edit == null) throw new InvalidOperationException("no active edit session");
                if (!edit.GetCanUndo())
                {
                    call.Succeed(new { performed = false, can_undo = false, can_redo = edit.GetCanRedo() });
                    return;
                }
                edit.Undo();
                call.Succeed(new { performed = true, can_undo = edit.GetCanUndo(), can_redo = edit.GetCanRedo() });
                return;
            }
            case "redo":
            {
                var edit = LiteHooks.ActiveEditRoot;
                if (edit == null) throw new InvalidOperationException("no active edit session");
                if (!edit.GetCanRedo())
                {
                    call.Succeed(new { performed = false, can_undo = edit.GetCanUndo(), can_redo = false });
                    return;
                }
                edit.Redo();
                call.Succeed(new { performed = true, can_undo = edit.GetCanUndo(), can_redo = edit.GetCanRedo() });
                return;
            }
            case "template/begin":
            {
                int index = p.TryGetProperty("index", out var ix) ? ix.GetInt32() : 0;
                call.Succeed(LiteHooks.BeginTemplate(index));
                return;
            }
            case "template/end":
            {
                string raw = LiteHooks.EndTemplate();
                using var d = JsonDocument.Parse(raw);
                call.Succeed(d.RootElement.Clone());
                return;
            }
            default:
                throw new ArgumentException($"unknown action '{call.Action}'");
        }
    }

    private static void RunEnum(IEnumerator e)
    {
        if (e == null) return;
        int guard = 0;
        while (e.MoveNext() && guard++ < 64) { }
    }

    private static IEnumerator RunExportVrm(PendingCall call)
    {
        var p = call.Payload;
        string outPath = p.TryGetProperty("path", out var pv) ? pv.GetString() : null;
        string version = p.TryGetProperty("version", out var vv) ? vv.GetString() : "1.0";
        string name = p.TryGetProperty("name", out var nv) && nv.ValueKind == JsonValueKind.String ? nv.GetString() : null;
        string author = p.TryGetProperty("author", out var av) && av.ValueKind == JsonValueKind.String ? av.GetString() : null;
        string modelVersion = p.TryGetProperty("model_version", out var mv) && mv.ValueKind == JsonValueKind.String ? mv.GetString() : null;
        bool combineHair = !p.TryGetProperty("combine_hair", out var ch) || ch.GetBoolean();
        bool shrinkTexture = p.TryGetProperty("shrink_texture", out var st) && st.GetBoolean();
        string matModeStr = p.TryGetProperty("material_reduction", out var mr) && mr.ValueKind == JsonValueKind.String ? mr.GetString() : "none";
        bool runMeshOpt = false;

        if (string.IsNullOrWhiteSpace(outPath))
        {
            call.Fail("path is required");
            yield break;
        }
        if (version != "1.0" && version != "0.0")
        {
            call.Fail("version must be '1.0' or '0.0'");
            yield break;
        }

        MaterialReductionMode matMode = (matModeStr ?? "none").ToLowerInvariant() switch
        {
            "low" => MaterialReductionMode.Low,
            "medium" => MaterialReductionMode.Medium,
            "high" => MaterialReductionMode.High,
            _ => MaterialReductionMode.None,
        };

        var edit = LiteHooks.ActiveEditRoot;
        var editor = UnityEngine.Object.FindObjectOfType<AvatarEditor>();
        if (edit == null || editor == null)
        {
            call.Fail("no open model in editor");
            yield break;
        }

        string dir = Path.GetDirectoryName(outPath);
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);

        bool enteredExport = false;
        try
        {
            // Enter native VRM Export screen so PhotoBoothViewModel initializes ExportSettings & PreviewAvatar.
            if (LiteHooks.ActiveExportScreen == null)
            {
                edit.EnterToVRMExport();
                enteredExport = true;
            }
        }
        catch (Exception ex)
        {
            call.Fail("EnterToVRMExport failed: " + ex.Message);
            yield break;
        }

        float deadline = Time.realtimeSinceStartup + 30f;
        PhotoBoothViewModel pb = null;
        while (Time.realtimeSinceStartup < deadline)
        {
            pb = editor._instantiatedPhotoBoothViewModel;
            if (pb == null && LiteHooks.ActiveExportScreen?.ObsoleteLegacyPhotoBoothViewModel != null)
                pb = LiteHooks.ActiveExportScreen.ObsoleteLegacyPhotoBoothViewModel.TryCast<PhotoBoothViewModel>();
            if (LiteHooks.ActiveExportScreen != null && pb != null && pb.ExportSettings != null && pb.PreviewAvatar != null)
                break;
            yield return null;
        }

        if (pb == null || pb.ExportSettings == null)
        {
            TryPopExportScreen(enteredExport);
            call.Fail("timed out waiting for VRM export screen initialization");
            yield break;
        }

        // Let the export preview settle for a few frames.
        for (int i = 0; i < 6; i++) yield return null;

        // Apply optional mesh/polygon reduction settings if provided.
        try
        {
            if (p.TryGetProperty("reduce_polygons", out var rp))
            {
                if (rp.ValueKind == JsonValueKind.True)
                {
                    runMeshOpt = true;
                }
                else if (rp.ValueKind == JsonValueKind.Object)
                {
                    runMeshOpt = true;
                    var red = pb.ExportSettings.MeshReduction;
                    if (red != null)
                    {
                        if (rp.TryGetProperty("hair", out var vh)) red.HairReductionStrength = vh.GetInt32();
                        if (rp.TryGetProperty("face", out var vf)) red.FaceReductionStrength = vf.GetInt32();
                        if (rp.TryGetProperty("body", out var vb)) red.BodyReductionStrength = vb.GetInt32();
                        if (rp.TryGetProperty("clothing", out var vc)) red.ClothingReductionStrength = vc.GetInt32();
                        if (rp.TryGetProperty("hair_smoothness", out var vs)) red.HairSmoothnessRate = vs.GetInt32();
                        if (rp.TryGetProperty("delete_transparent_mesh", out var ve)) red.MeshErasure = ve.GetBoolean();
                    }
                }
            }
        }
        catch (Exception ex)
        {
            TryPopExportScreen(enteredExport);
            call.Fail("applying polygon reduction settings failed: " + ex.Message);
            yield break;
        }

        bool finished = false;
        bool succeeded = false;
        double lastProgress = 0.0;

        var onSuccess = DelegateSupport.ConvertDelegate<Il2CppSystem.Action>(new Action(() =>
        {
            succeeded = true;
            finished = true;
        }));
        var onFailure = DelegateSupport.ConvertDelegate<Il2CppSystem.Action>(new Action(() =>
        {
            succeeded = false;
            finished = true;
        }));
        var onProgress = DelegateSupport.ConvertDelegate<Il2CppSystem.Action<double>>(new Action<double>(prog =>
        {
            lastProgress = prog;
        }));

        try
        {
            Il2CppSystem.Collections.IEnumerator exportRoutine;
            if (version == "1.0")
            {
                var meta = pb.ExportSettings.VRM10MetaData ?? VRoidStudioExportUtil.BuildDefaultVRM10MetaData();
                if (!string.IsNullOrWhiteSpace(name)) meta.Name = name;
                else if (string.IsNullOrWhiteSpace(meta.Name)) meta.Name = Path.GetFileNameWithoutExtension(outPath);

                if (!string.IsNullOrWhiteSpace(modelVersion)) meta.Version = modelVersion;

                if (meta.Authors == null) meta.Authors = new Il2CppSystem.Collections.Generic.List<string>();
                if (!string.IsNullOrWhiteSpace(author))
                {
                    meta.Authors.Clear();
                    meta.Authors.Add(author);
                }
                else if (meta.Authors.Count == 0)
                {
                    meta.Authors.Add("VRoid");
                }
                exportRoutine = pb.ExportVRM1(outPath, meta, combineHair, shrinkTexture, matMode, runMeshOpt, onSuccess, onFailure, onProgress);
            }
            else
            {
                var meta = pb.ExportSettings.VRM0MetaData ?? VRoidStudioExportUtil.BuildDefaultVRM0MetaData();
                if (!string.IsNullOrWhiteSpace(name)) meta.title = name;
                else if (string.IsNullOrWhiteSpace(meta.title)) meta.title = Path.GetFileNameWithoutExtension(outPath);

                if (!string.IsNullOrWhiteSpace(author)) meta.author = author;
                else if (string.IsNullOrWhiteSpace(meta.author)) meta.author = "VRoid";

                if (!string.IsNullOrWhiteSpace(modelVersion)) meta.version = modelVersion;

                exportRoutine = pb.ExportVRM0(outPath, meta, combineHair, shrinkTexture, matMode, runMeshOpt, onSuccess, onFailure, onProgress);
            }

            editor.StartCoroutine(exportRoutine);
        }
        catch (Exception ex)
        {
            TryPopExportScreen(enteredExport);
            call.Fail("starting native VRM export coroutine failed: " + ex.Message);
            yield break;
        }

        float exportDeadline = Time.realtimeSinceStartup + 210f;
        while (!finished && Time.realtimeSinceStartup < exportDeadline)
        {
            yield return null;
        }

        // Return cleanly to the edit screen so the resident session keeps working without reopening.
        TryPopExportScreen(enteredExport);
        for (int i = 0; i < 4; i++) yield return null;

        if (!finished)
        {
            call.Fail($"VRM export timed out (last progress {lastProgress:F2})");
            yield break;
        }
        if (!succeeded || !File.Exists(outPath))
        {
            call.Fail("native VRM export reported failure or did not write target file");
            yield break;
        }

        var fi = new FileInfo(outPath);
        call.Succeed(new
        {
            path = outPath,
            version,
            bytes = fi.Length,
            combine_hair = combineHair,
            shrink_texture = shrinkTexture,
            material_reduction = matMode.ToString().ToLowerInvariant(),
            reduce_polygons = runMeshOpt,
        });
    }

    private static void TryPopExportScreen(bool entered)
    {
        if (!entered) return;
        try { LiteHooks.ActiveExportScreen?.PopScreen(); }
        catch { }
    }
}
