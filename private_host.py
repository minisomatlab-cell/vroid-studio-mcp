"""Give Doorstop a private BepInEx root while sharing the installed Unity player."""

from pathlib import Path
import _winapi
import os
import shutil

HOST = Path(__file__).resolve().parent / ".host" / "BepInEx"


def prepare(studio):
    source = studio / "BepInEx"
    HOST.mkdir(parents=True, exist_ok=True)
    core = HOST / "core"
    runtime_core = source / "core"
    if not (runtime_core / "BepInEx.Unity.IL2CPP.dll").is_file():
        raise FileNotFoundError(f"No BepInEx IL2CPP runtime at {runtime_core}")
    if os.path.lexists(core) and not (core.is_dir() and core.samefile(runtime_core)):
        if not core.is_junction():
            raise ValueError(f"Expected a directory junction at {core}")
        core.rmdir()
    if not os.path.lexists(core):
        _winapi.CreateJunction(str(runtime_core), str(core))
    cfg = HOST / "config"
    cfg.mkdir(exist_ok=True)
    # BepInEx accepts an explicit parent for the prebuilt interop directory.
    (cfg / "BepInEx.cfg").write_text(
        "[IL2CPP]\nUpdateInteropAssemblies = false\n"
        f"IL2CPPInteropAssembliesPath = {source}\n"
        "[Logging.Console]\nEnabled = false\n",
        encoding="utf-8",
    )
    plugins = HOST / "plugins"
    plugins.mkdir(exist_ok=True)
    upstream = source / "plugins" / "VroidStudioMcp.dll"
    dest = plugins / upstream.name
    if not dest.exists() or upstream.stat().st_mtime_ns != dest.stat().st_mtime_ns:
        shutil.copy2(upstream, dest)
    return HOST
