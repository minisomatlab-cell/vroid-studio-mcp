"""Build the optional UI companion against the prepared private Studio installation, offline."""

from pathlib import Path
import re
import os
import shutil
import subprocess
import tempfile

from studio_bridge import INSTALL, RUNTIME, maintenance_lock


def build():
    with maintenance_lock():
        return _build()


def _build():
    import psutil

    if any(
        p.info["exe"] and Path(p.info["exe"]).resolve() == INSTALL / "VRoidStudio.exe"
        for p in psutil.process_iter(["name", "exe"])
        if (p.info["name"] or "").lower() == "vroidstudio.exe"
    ):
        raise RuntimeError("Wait until the private worker is closed before rebuilding the companion")
    dotnet = shutil.which("dotnet")
    if not dotnet:
        raise RuntimeError("The .NET SDK is needed to build the private export controls")
    sdks = subprocess.check_output([dotnet, "--list-sdks"], encoding="utf8")
    rows = re.findall(r"^([\w.+-]+) \[(.+?)\]$", sdks, re.M)
    if not rows:
        raise RuntimeError("No .NET SDK was found")
    version, root = rows[-1]
    compiler = Path(root) / version / "Roslyn/bincore/csc.dll"
    libs = {
        INSTALL
        / "dotnet": [
            "System.Private.CoreLib",
            "System.Runtime",
            "System.Collections",
            "System.Text.Json",
            "System.Memory",
            "System.IO",
            "System.IO.FileSystem",
            "System.Threading",
            "netstandard",
            "mscorlib",
        ],
        INSTALL / "BepInEx/core": ["BepInEx.Core", "BepInEx.Unity.IL2CPP", "Il2CppInterop.Runtime", "0Harmony"],
        INSTALL / "BepInEx/plugins": ["VroidStudioMcp"],
        INSTALL
        / "BepInEx/interop": [
            "Il2Cppmscorlib",
            "UnityEngine.CoreModule",
            "UnityEngine.UI",
            "UnityEngine.UIModule",
            "UnityEngine.ScreenCaptureModule",
            "UnityEngine.TextRenderingModule",
            "VRoid.Studio",
            "VRoid.UI",
            "Xamarin.Forms.Core",
        ],
    }
    target = INSTALL / "BepInEx/plugins/VroidMcpExportControls.dll"
    with tempfile.TemporaryDirectory(prefix="export-build-", dir=RUNTIME) as tmp:
        output = Path(tmp) / target.name
        command = [
            dotnet,
            str(compiler),
            "-nologo",
            "-nostdlib+",
            "-target:library",
            "-optimize+",
            "-deterministic+",
            "-langversion:latest",
            f"-out:{output}",
        ]
        command.extend(
            f"-reference:{folder/(name+'.dll')}" for folder, names in libs.items() for name in names
        )
        command.extend(str(p) for p in sorted(Path(__file__).with_name("bridge").glob("*.cs")))
        subprocess.run(command, check=True)
        staged = target.with_suffix(".dll.new")
        try:
            shutil.copy2(output, staged)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    print(build())
