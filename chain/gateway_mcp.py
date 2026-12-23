"""The agent's side of the GitHub gateway: an MCP server on stdin and stdout, built on the official SDK (#744).

`pr-chain gateway mcp` starts it in the gateway's own environment; the kit never imports it. It has no token and decides
nothing: it shows the list of calls in gateway.py and hands each call to the service, which checks and answers it."""
import argparse
import asyncio
import json

import gateway
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server


async def hand_over(sock, request):
    """The service's answer. The connection closes when the agent gives up."""
    try:
        reader, writer = await asyncio.open_unix_connection(sock)
    except PermissionError as exc:
        return {"error": f"This agent is not allowed to open the GitHub gateway's socket ({exc.strerror}). Nothing was sent."}
    except OSError:
        return {"error": gateway.DOWN}
    try:
        writer.write(json.dumps(request).encode() + b"\n")
        await writer.drain()
        return json.loads(await reader.read())
    except (OSError, ValueError):
        return {"error": "The GitHub gateway stopped before it answered. If this call was a comment or a label, read the issue "
                         f"before you send it again. A person starts the gateway with: {gateway.START}"}
    finally:
        writer.close()


async def serve(agent, sock, only):
    async def list_tools(_ctx, _params):
        return types.ListToolsResult(tools=[types.Tool(name=name, description=call.about, input_schema=gateway.schema(call),
                                                       annotations=types.ToolAnnotations(read_only_hint=not call.writes))
                                            for name, call in gateway.CALLS.items()])

    async def call_tool(_ctx, params):
        answer = await hand_over(sock, {"agent": agent, "only": only, "tool": params.name, "args": params.arguments or {}})
        failed = "result" not in answer
        text = answer["error"] if failed else json.dumps(answer["result"], ensure_ascii=False, indent=1)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=failed)

    server = Server("pr-chain-github", on_list_tools=list_tools, on_call_tool=call_tool,
                    instructions="GitHub for this project. Calls wait in line, so GitHub's limits are never reached; a call can "
                                 "take minutes. Do not use gh or the GitHub API beside it. What is not a tool here, such as merging, "
                                 "approving, closing, deleting, pushing, settings, secrets, workflows and releases, is refused: "
                                 "say in a comment what is needed, and a person or the chain decides.")
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", required=True)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--only", type=int)
    a = ap.parse_args()
    asyncio.run(serve(a.agent, a.socket, a.only))
