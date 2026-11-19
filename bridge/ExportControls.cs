// Operates the visible Unity export form of our own disposable Studio worker.
// The host verifies the rendered control before each action. No OS input is generated.
using System;
using System.IO;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using BepInEx;
using BepInEx.Unity.IL2CPP;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;

namespace VroidMcp.ExportControls;

[BepInPlugin("local.vroidmcp.exportcontrols", "Private Studio export controls", "1.0.0")]
[BepInDependency("com.kokokoshka.vroidstudiomcp")]
public sealed class ExportPlugin : BasePlugin
{
    public override void Load()
    {
        string[] args = Environment.GetCommandLineArgs();
        int i = Array.IndexOf(args, "-vroidMcpJob");
        if (i < 0 || i + 1 >= args.Length || !Path.IsPathFullyQualified(args[i + 1])) return;
        ExportForm.DirectoryPath = Path.Combine(args[i + 1], "export-form");
        Directory.CreateDirectory(ExportForm.DirectoryPath);
        CustomLibrary.Install();
        AddComponent<ExportForm>();
    }
}

public sealed class ExportForm : MonoBehaviour
{
    public ExportForm(IntPtr ptr) : base(ptr) { }
    internal static string DirectoryPath = "";
    private string lastId = "";
    private float nextPoll;

    public void Update()
    {
        if (Time.unscaledTime < nextPoll) return;
        nextPoll = Time.unscaledTime + .08f;
        string request;
        using (var pending = Directory.EnumerateFiles(DirectoryPath, "request-*.json").GetEnumerator())
        {
            if (!pending.MoveNext()) return;
            request = pending.Current;
        }
        string id = "";
        object response;
        try
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(request));
            var args = doc.RootElement;
            id = args.GetProperty("id").GetString();
            File.Delete(request);
            if (Path.GetFileName(request) != "request-" + id + ".json") return;
            if (id == lastId || !Guid.TryParseExact(id, "N", out _)) return;
            lastId = id;
            string hit = Act(args);
            response = new { id, ok = true, hit };
        }
        catch (Exception ex)
        {
            response = new { id, ok = false, error = ex.Message };
        }
        try
        {
            if (!Guid.TryParseExact(id, "N", out _)) return;
            string destination = Path.Combine(DirectoryPath, "response-" + id + ".json");
            File.WriteAllText(destination + ".tmp", JsonSerializer.Serialize(response));
            File.Move(destination + ".tmp", destination);
        }
        catch (IOException) { } // The host may already have cancelled and closed the private worker.
    }

    private static string Act(JsonElement args)
    {
        string action = args.GetProperty("action").GetString();
        if (action == "begin_clothing_template") return CustomLibrary.BeginTemplate(args.GetProperty("index").GetInt32());
        if (action == "end_clothing_template") return CustomLibrary.EndTemplate();
        if (action == "set_quality")
        {
            float scale = args.GetProperty("render_scale").GetSingle();
            int samples = args.GetProperty("msaa_samples").GetInt32();
            if (!(scale >= 1 && scale <= 4) || (samples != 0 && samples != 1 && samples != 2 && samples != 4 && samples != 8))
                throw new ArgumentOutOfRangeException("preview quality");
            var ctx = new VroidStudioMcp.CommandDispatcher.Context { Args = new[] { scale.ToString(CultureInfo.InvariantCulture) } };
            VroidStudioMcp.RenderHandlers.Scale(ctx);
            if (ctx.Error != null) throw new ArgumentException(ctx.Error);
            ctx.Args = new[] { samples.ToString(CultureInfo.InvariantCulture) };
            VroidStudioMcp.RenderHandlers.Msaa(ctx);
            if (ctx.Error != null) throw new ArgumentException(ctx.Error);
            return "applied";
        }
        if (action == "preview_target")
        {
            var rt = VroidStudioMcp.Screenshot.ResolvePreviewRT();
            if (rt == null) throw new InvalidOperationException("No live preview texture");
            return JsonSerializer.Serialize(new { width = rt.width, height = rt.height, aa = rt.antiAliasing });
        }
        if (action == "capture_form")
        {
            string filename = args.GetProperty("id").GetString() + ".png";
            byte[] pixels = VroidStudioMcp.Screenshot.FullWindowPng(false);
            if (pixels == null || pixels.Length == 0) throw new IOException("Native export form capture produced no pixels");
            File.WriteAllBytes(Path.Combine(DirectoryPath, filename), pixels);
            return filename;
        }
        if (action != "press" && action != "scroll_bottom" && action != "edit_field" && action != "export_labels" && action != "export_menu")
            throw new ArgumentException("Unknown export form action");
        float x = args.GetProperty("x").GetSingle(), y = args.GetProperty("y").GetSingle();
        if (!(x >= 0 && x < 1 && y >= 0 && y < 1)) throw new ArgumentOutOfRangeException("point");
        var system = EventSystem.current;
        if (system == null) throw new InvalidOperationException("Export UI has no event system");
        var pointer = new PointerEventData(system);
        pointer.position = new Vector2(x * Screen.width, (1 - y) * Screen.height);
        pointer.pressPosition = pointer.position;
        pointer.button = PointerEventData.InputButton.Left;
        pointer.pointerId = -1;
        pointer.clickTime = Time.unscaledTime;
        if (action == "export_labels" || action == "export_menu")
        {
            var labels = new List<string>();
            var buttons = new List<GameObject>();
            foreach (var label in UnityEngine.Object.FindObjectsOfType<Text>())
            {
                string s = (label.text ?? "").Trim();
                if (!(s.Contains("VRM") || s.Contains("エクスポート"))) continue;
                var owner = ExecuteEvents.GetEventHandler<IPointerClickHandler>(label.gameObject);
                var components = new List<string>();
                if (owner)
                {
                    foreach (var component in owner.GetComponents<Component>()) components.Add(component.GetIl2CppType().Name);
                }
                labels.Add(s + "@" + (owner ? owner.name : label.gameObject.name) + "[" + string.Join(",",components) + "]");
                if (s == "VRMエクスポート" || s == "Export as VRM" || s == "Export VRM")
                {
                    var target = ExecuteEvents.GetEventHandler<IPointerClickHandler>(label.gameObject);
                    if (target) buttons.Add(label.gameObject);
                }
            }
            if (action == "export_labels") return string.Join(" | ", labels);
            if (buttons.Count != 1) throw new InvalidOperationException("Native VRM menu candidates: " + buttons.Count);
            var rect = buttons[0].GetComponent<RectTransform>();
            var canvas = buttons[0].GetComponentInParent<Canvas>();
            pointer.position = RectTransformUtility.WorldToScreenPoint(
                canvas && canvas.renderMode != RenderMode.ScreenSpaceOverlay ? canvas.worldCamera : null,
                rect.TransformPoint(rect.rect.center));
            pointer.pressPosition = pointer.position;
            return Press(buttons[0], pointer);
        }
        var hits = new Il2CppSystem.Collections.Generic.List<RaycastResult>();
        system.RaycastAll(pointer, hits);
        if (hits.Count == 0) throw new InvalidOperationException("No export control at the identified pixel");
        var ray = hits[0];
        var node = ray.gameObject;
        pointer.pointerCurrentRaycast = ray;
        pointer.pointerPressRaycast = ray;
        if (action == "scroll_bottom")
        {
            var scroll = node.GetComponentInParent<ScrollRect>();
            if (!scroll || !scroll.vertical) throw new InvalidOperationException("No vertical export form at " + node.name);
            scroll.StopMovement();
            scroll.verticalNormalizedPosition = 0;
            return scroll.name;
        }
        if (action == "edit_field")
        {
            var text = args.GetProperty("text").GetString();
            var field = node.GetComponentInParent<InputField>();
            if (field && field.IsInteractable())
            {
                field.text = text;
                field.onEndEdit.Invoke(text);
                return field.name;
            }
            throw new InvalidOperationException("No editable metadata field at " + node.name);
        }
        return Press(node, pointer);
    }

    private static string Press(GameObject node, PointerEventData pointer)
    {
        var clicked = ExecuteEvents.GetEventHandler<IPointerClickHandler>(node);
        if (!clicked) throw new InvalidOperationException("No clickable export control at " + node.name);
        // Confirming export closes the modal and destroys its Button during the callback.
        string controlName = clicked.name;
        var selected = clicked.GetComponent<Selectable>();
        if (selected && !selected.IsInteractable()) throw new InvalidOperationException("Export control is disabled");
        pointer.eligibleForClick = true;
        pointer.clickCount = 1;
        pointer.pointerEnter = node;
        ExecuteEvents.ExecuteHierarchy(node, pointer, ExecuteEvents.pointerEnterHandler);
        var pressed = ExecuteEvents.ExecuteHierarchy(node, pointer, ExecuteEvents.pointerDownHandler);
        pointer.pointerPress = pressed ? pressed : clicked;
        ExecuteEvents.Execute(pointer.pointerPress, pointer, ExecuteEvents.pointerUpHandler);
        ExecuteEvents.Execute(clicked, pointer, ExecuteEvents.pointerClickHandler);
        return controlName;
    }
}
