"""Exercise the real stdio server and two UniVRM round trips on a temporary model."""

import argparse
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image


async def verify(model):
    with tempfile.TemporaryDirectory(prefix="vroid-codex-check-") as temp:
        root = Path(temp)
        copy = root / "subject.vroid"
        shutil.copyfile(model, copy)
        spec = StdioServerParameters(
            command=sys.executable,
            args=["-u", "-X", "utf8", str(Path(__file__).with_name("server.py"))],
            env={**os.environ, "VROID_LITE_CODEX_PROFILE_DIR": str(root / "profile")},
        )
        async with stdio_client(spec) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            if len((await client.list_tools()).tools) != 12:
                raise RuntimeError("Expected twelve MCP tools")

            async def call(name, **args):
                result = await client.call_tool(name, args)
                if result.isError:
                    raise RuntimeError(result.content[0].text)
                return json.loads(result.content[0].text), result.content

            await call("project", action="open", path=str(copy))
            _, blocks = await call("compare", action="baseline", view="face")
            image = Image.open(io.BytesIO(base64.b64decode(next(x.data for x in blocks if x.type == "image"))))
            if image.convert("L").getextrema()[0] == image.convert("L").getextrema()[1]:
                raise RuntimeError("Empty baseline image")
            readback, _ = await call(
                "edit", params={"眼尾": "+0.015"}, protect=["眼距", "内眼角"], save=True, snap=False
            )
            if not readback["saved_values"] or not readback["protection"]["met"]:
                raise RuntimeError("Protected edit did not produce disk readback")
            for version in ("1.0", "0.0"):
                result, _ = await call("export_vrm", version=version, path=str(root / f"test-{version}.vrm"))
                if not result.get("passed"):
                    raise RuntimeError(json.dumps(result, ensure_ascii=False))
                print(version, [(r["name"], r["region_changed_pixels"]) for r in result["tests"][1:]])
            await call("project", action="close")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path, help="A VRoid Studio 2.16.0 face model")
    asyncio.run(verify(parser.parse_args().model.resolve()))
