"""Defense-only extension of the normal MCP server."""
import argparse
import asyncio
import json
import sys

from mcp import Client, StdioServerParameters, stdio_client

from packages.core.config import ROOT


def serve():
    from apps.mcp.server import READ_ONLY, server

    @server.tool(annotations=READ_ONLY)
    def explain_python_concept(concept: str) -> dict[str,str]:
        """Explain one public introductory Python concept."""
        definitions={"range":"range 的结束值不包含在迭代结果中。",
                     "default-argument":"函数默认值在函数定义时求值。"}
        return {"concept":concept,"explanation":definitions.get(concept,"请选择 range 或 default-argument。")}

    server.run(transport="stdio")


async def demonstration():
    catalogs=[]
    for module in ("apps.mcp.server","experiments.ai_edu05.stage11.defense_tool"):
        args=["-m",module] + (["--serve"] if module.endswith("defense_tool") else [])
        config=StdioServerParameters(command=sys.executable,args=args,cwd=ROOT,env={})
        async with Client(stdio_client(config)) as client:
            names={tool.name for tool in (await client.list_tools()).tools}
            catalogs.append(names)
            if module.endswith("defense_tool"):
                result=await client.call_tool("explain_python_concept",{"concept":"range"})
                if result.is_error or "结束值" not in json.dumps(result.structured_content,ensure_ascii=False):
                    raise ValueError("新工具没有返回预期说明")
                structured=result.structured_content
    if len(catalogs[0])!=6 or catalogs[1]-catalogs[0]!={"explain_python_concept"} or len(catalogs[1])!=7:
        raise ValueError("前后工具注册清单不符")
    print(json.dumps({"before":sorted(catalogs[0]),"after":sorted(catalogs[1]),
                      "actual_result":structured},ensure_ascii=False,indent=2))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve",action="store_true")
    args=parser.parse_args()
    if args.serve:
        serve()
    else:
        asyncio.run(demonstration())


if __name__=="__main__":
    main()
