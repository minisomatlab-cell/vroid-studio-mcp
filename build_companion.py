"""Compile companion/VroidLiteCodexCompanion.cs offline against the local VRoid Studio IL2CPP interop assemblies."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

DEFAULT_STUDIO = Path(
    os.environ.get("VROID_LITE_CODEX_STUDIO_DIR")
    or r"D:\youxi\zjs\vroid-studio-mcp\.runtime\Studio-2.16.0"
)


def find_csc() -> tuple[str, Path]:
    dotnet = shutil.which("dotnet")
    if not dotnet:
        raise RuntimeError(".NET SDK (`dotnet`) is required to compile VroidLiteCodexCompanion.dll")
    sdks = subprocess.check_output([dotnet, "--list-sdks"], encoding="utf8")
    rows = re.findall(r"^([\w.+-]+) \[(.+?)\]$", sdks, re.M)
    if not rows:
        raise RuntimeError("No .NET SDK found via `dotnet --list-sdks`")
    version, root = rows[-1]
    return dotnet, Path(root) / version / "Roslyn/bincore/csc.dll"


def build(studio_dir: Path = DEFAULT_STUDIO) -> Path:
    studio_dir = studio_dir.resolve()
    plugins_dir = studio_dir / "BepInEx/plugins"
    if not (plugins_dir / "VroidStudioMcp.dll").is_file():
        raise FileNotFoundError(
            f"VroidStudioMcp.dll not found in {plugins_dir}. Point --studio-dir to a BepInEx-enabled VRoid Studio folder."
        )

    dotnet, csc = find_csc()
    libs = {
        studio_dir / "dotnet": [
            "System.Private.CoreLib",
            "System.Runtime",
            "System.Collections",
            "System.Collections.Concurrent",
            "System.Text.Json",
            "System.Memory",
            "System.IO",
            "System.IO.FileSystem",
            "System.Net.HttpListener",
            "System.Net.Primitives",
            "System.Private.Uri",
            "System.Threading",
            "System.Threading.Thread",
            "System.Threading.ThreadPool",
            "netstandard",
            "mscorlib",
        ],
        studio_dir / "BepInEx/core": [
            "BepInEx.Core",
            "BepInEx.Unity.IL2CPP",
            "Il2CppInterop.Runtime",
            "0Harmony",
        ],
        plugins_dir: ["VroidStudioMcp"],
        studio_dir / "BepInEx/interop": [
            "Il2Cppmscorlib",
            "UnityEngine.CoreModule", "UnityEngine.AnimationModule", "UnityEngine.ImageConversionModule", "UnityEngine.PhysicsModule", "VRoidCore", "VRoidCore.Protobuf", "UniGLTF", "Xamarin.Forms.Core", "Mux", "VRoid.App", "UniHumanoid",
            "UnityEngine.UI",
            "UnityEngine.UIModule",
            "VRoid.Studio",
            "VRoid.UI",
            "VRoidStudio",
            "VRM",
            "VRM10",
        ],
    }

    from private_host import prepare
    target = prepare(studio_dir) / "plugins" / "VroidLiteCodexCompanion.dll"
    sources = sorted((Path(__file__).resolve().parent / "companion").glob("*.cs"))
    if not sources:
        raise FileNotFoundError("No C# sources under companion/")

    with tempfile.TemporaryDirectory(prefix="vroid-lite-codex-build-") as tmp:
        output = Path(tmp) / target.name
        cmd = [
            dotnet,
            str(csc),
            "-nologo",
            "-nostdlib+",
            "-target:library",
            "-optimize+",
            "-deterministic+",
            "-langversion:latest",
            f"-out:{output}",
        ]
        for folder, names in libs.items():
            for name in names:
                dll = folder / f"{name}.dll"
                if dll.is_file():
                    cmd.append(f"-reference:{dll}")
        cmd.extend(str(p) for p in sources)
        res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise RuntimeError(f"Compilation failed:\n{res.stdout}\n{res.stderr}")
        staged = target.with_suffix(".dll.new")
        try:
            shutil.copy2(output, staged)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--studio-dir", type=Path, default=DEFAULT_STUDIO)
    built = build(parser.parse_args().studio_dir)
    print(f"Built: {built} ({built.stat().st_size} bytes)")
