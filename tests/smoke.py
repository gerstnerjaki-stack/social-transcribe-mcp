import asyncio, sys, os, tempfile
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

async def main():
    p = StdioServerParameters(command=sys.executable, args=[os.path.join(HERE, "server.py")],
                              env={**os.environ, "TRANSCRIBE_HOME": os.environ.get("TRANSCRIBE_HOME", tempfile.mkdtemp())})
    async with stdio_client(p) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("TOOLS:", [t.name for t in tools.tools])
            print("PROMPTS:", [x.name for x in (await s.list_prompts()).prompts])
            for name, args in [
                *([("transcribe", {"url": sys.argv[1]})] if len(sys.argv) > 1 else []),
                ("transcribe", {"url": "Check this out https://www.instagram.com/reel/Dg8uZ1RxJWY/?igsh=abc", "format": "text"}),
                ("get_frames", {"id_or_url": "video", "count": 3}),
                ("list_saved_transcripts", {"query": "retest"}),
                ("get_comments", {"url": "https://www.instagram.com/reel/Dg7rtLnsf3M/"}),
            ]:
                res = await s.call_tool(name, args)
                print(f"\n===== {name} {args} error={res.is_error}")
                for c in res.content:
                    print(c.text[:900] if c.type == "text" else f"<{c.type} {getattr(c,"mime_type","")} {len(getattr(c,'data',''))} b64 chars>")

asyncio.run(main())
