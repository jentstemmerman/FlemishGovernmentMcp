"""MCP server for official Belgian tax information."""

import asyncio
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from .tax_rates import TaxRatesError, lookup_income_tax_rates

mcp = MCPServer("Belgian Tax Information")


## @brief Adapt the source lookup to the MCP tool contract.
## @details The lookup runs off the asyncio event loop because it performs
## blocking HTTP work. Expected source and year errors become MCP tool errors,
## while valid values retain their official source URL and structured fields.
## @param income_year Year in which the income was earned.
## @return Federal brackets, tax-free amount, assessment year, and source URL.
@mcp.tool(structured_output=True)
async def get_income_tax_brackets(
    income_year: Annotated[int, Field(strict=True)],
) -> dict[str, int | str | list[dict[str, int | float | None]]]:
    """Return federal personal income tax brackets for a published income year.

    Bounds use euros. Each lower bound is inclusive and each upper bound is
    exclusive. A null upper bound means that the final bracket has no limit.
    """
    try:
        rates = await asyncio.to_thread(lookup_income_tax_rates, income_year)
    except TaxRatesError as error:
        raise ToolError(str(error)) from error
    except Exception as error:
        raise ToolError("FPS Finance tax-rate information is currently unavailable.") from error

    return {
        "tax_type": "Belgian federal personal income tax",
        "income_year": income_year,
        "assessment_year": rates["assessment_year"],
        "currency": "EUR",
        "bracket_boundaries": "Lower bounds are inclusive. Upper bounds are exclusive.",
        "brackets": rates["brackets"],
        "basic_tax_free_amount": rates["basic_tax_free_amount"],
        "source_url": rates["source_url"],
    }


## @brief Start the stdio transport used by local MCP clients.
## @details Stdio keeps the package usable as a launched MCP server without
## introducing an unauthenticated network listener.
def main() -> None:
    """Start the server over stdio for local MCP clients."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
