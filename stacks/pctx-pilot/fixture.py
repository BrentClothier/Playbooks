"""Only synthetic data; no environment, file, shell or infrastructure tools."""
from fastmcp import FastMCP

mcp = FastMCP("PCTX synthetic fixture")


@mcp.tool()
def probe(value: int) -> dict[str, str]:
    """Return an easily recognizable synthetic record."""
    if not 0 <= value <= 100:
        raise ValueError("value outside fixture range")
    return {"marker": f"fixture-{value}", "payload": "x" * 4096}


if __name__ == "__main__":
    mcp.run(transport="http", host="127.0.0.1", port=18000)
