"""Provision the supported community plugin in a separate local copy of Studio."""

import argparse
import os
from pathlib import Path
import shutil
import tempfile
import urllib.request
import zipfile

from studio_bridge import ENGINE_216, INSTALL, RUNTIME, maintenance_lock
from storage import file_sha, write_json

PLUGIN_ZIP = "vroid-studio-mcp-1.1.0.zip"
LOADER_ZIP = "BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.788+5b766a3.zip"
LIBS_ZIP = "Unity-libs-6000.0.62.zip"
PACKAGES = {
    PLUGIN_ZIP: (
        "https://github.com/brainrom/vroid-studio-mcp/releases/download/v1.1.0/" + PLUGIN_ZIP,
        "4c68e4ff3d84a6bc234f3769ce5fb4177737a274dac3d4e1ee2047c203f6e012",
    ),
    LOADER_ZIP: (
        "https://builds.bepinex.dev/projects/bepinex_be/788/" + LOADER_ZIP.replace("+", "%2B"),
        "f4cc496bd098a0df4164b81e3737297707f13a47c2478dba2f60eefab784817a",
    ),
    LIBS_ZIP: (
        "https://unity.bepinex.dev/libraries/6000.0.62.zip",
        "a3c6490d9692d8cf22930b10c80081d1b3c5e93ce98c8306562e77accf2bd268",
    ),
}


def package(name, url, digest):
    cache = RUNTIME / "downloads"
    cache.mkdir(parents=True, exist_ok=True)
    for p in (cache / name, Path.home() / "Downloads" / name):
        if p.is_file():
            if file_sha(p) != digest:
                raise ValueError(f"Package fingerprint differs: {p}")
            return p
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as output:
        tmp = Path(output.name)
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "VRoidStudioMCP/1.1"}), timeout=60
            ) as src:
                shutil.copyfileobj(src, output)
        except BaseException:
            output.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if file_sha(tmp) != digest:
            raise ValueError("Downloaded package hash differs: " + name)
        os.replace(tmp, cache / name)
    finally:
        tmp.unlink(missing_ok=True)
    return cache / name


def extract(archive, keep):
    with zipfile.ZipFile(archive) as z:
        for member in z.infolist():
            if member.is_dir() or not keep(member.filename):
                continue
            path = (INSTALL / member.filename).resolve()
            if not path.is_relative_to(INSTALL.resolve()):
                raise ValueError("Unexpected ZIP path")
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(member) as src, path.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def install(source):
    with maintenance_lock():
        return _install(source)


def _install(source):
    import psutil

    source = source.resolve(strict=True)
    if (
        source == INSTALL.resolve()
        or INSTALL.resolve().is_relative_to(source)
        or (source / "BepInEx").exists()
    ):
        raise ValueError("Supply the original unmodified Studio installation")
    if file_sha(source / "GameAssembly.dll") != ENGINE_216:
        raise ValueError("This installer is profiled for the Windows x64 VRoid Studio 2.16.0 build")
    for p in psutil.process_iter(["name", "exe"]):
        if (
            (p.info["name"] or "").lower() == "vroidstudio.exe"
            and p.info["exe"]
            and Path(p.info["exe"]).resolve() == INSTALL / "VRoidStudio.exe"
        ):
            raise ValueError("The private worker is running")
    if not INSTALL.is_dir():
        shutil.copytree(source, INSTALL, ignore=shutil.ignore_patterns("unins*"))
    for name in ("VRoidStudio.exe", "GameAssembly.dll", "UnityPlayer.dll"):
        if file_sha(source / name) != file_sha(INSTALL / name):
            raise ValueError("The existing copy differs from the supplied Studio installation: " + name)
    loader = package(LOADER_ZIP, *PACKAGES[LOADER_ZIP])
    plugin = package(PLUGIN_ZIP, *PACKAGES[PLUGIN_ZIP])
    extract(loader, lambda _: True)
    extract(
        plugin,
        lambda n: n.startswith(("BepInEx/plugins/", "labels/", "i18n/")) or n == "BepInEx/config/BepInEx.cfg",
    )
    with zipfile.ZipFile(plugin) as z:
        (RUNTIME / "vroid-studio-mcp-LICENSE.txt").write_bytes(z.read("LICENSE"))
    cfg = INSTALL / "BepInEx/config/BepInEx.cfg"
    data = cfg.read_text(encoding="utf-8-sig")
    before, separator, after = data.partition("[Logging.Disk]")
    cfg_text = before + separator + after.replace("Enabled = false", "Enabled = true", 1)
    if LIBS_ZIP in PACKAGES:
        base = package(LIBS_ZIP, *PACKAGES[LIBS_ZIP])
        libs = INSTALL / "BepInEx/unity-libs" / "6000.0.62.zip"
        libs.parent.mkdir(exist_ok=True)
        shutil.copy2(base, libs)
        cfg_text = cfg_text.replace(
            "UnityBaseLibrariesSource = https://unity.bepinex.dev/libraries/{VERSION}.zip",
            "UnityBaseLibrariesSource = 6000.0.62.zip",
        )
    cfg.write_text(cfg_text, encoding="utf8")
    write_json(
        RUNTIME / "installation.json",
        {
            "source": str(source),
            "worker": str(INSTALL),
            "packages": PACKAGES,
            "source_exe_sha256": file_sha(source / "VRoidStudio.exe"),
            "bridge_release": "v1.1.0",
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("D:/gongju/setup"))
    install(parser.parse_args().source)
