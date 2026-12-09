"""MCP prompts: ready-made workflows for the assistant."""

from __future__ import annotations

from fastmcp import FastMCP


def register(mcp: FastMCP) -> None:

    @mcp.prompt()
    def complete_diagnosis(serial_number: str) -> str:
        """Complete diagnostic workflow for a FAIL vehicle."""
        return (
            f"Perform a complete diagnosis of the vehicle {serial_number}:\n\n"
            f"1. get_diagnostic_details('{serial_number}') — technical parameters\n"
            f"2. get_area_breakdown('{serial_number}') — traffic light by area\n"
            f"3. find_similar_cases('{serial_number}', top_k=3) — similar historical cases\n"
            f"4. If cases score above 0.85 and all suggest the same actions, propose them.\n"
            f"   If they suggest different actions, present them all: the cause is ambiguous.\n"
            f"   Otherwise, analyze the RED anomalies and formulate a recommendation.\n"
            f"5. If requested, call generate_repair_report('{serial_number}').\n"
        )

    @mcp.prompt()
    def report_fleet() -> str:
        """Comprehensive executive report on the fleet and sales."""
        return (
            "Generate a complete executive report:\n\n"
            "1. fleet_stats() — general overview\n"
            "2. failure_area_heatmap() — failure distribution by area\n"
            "3. sales_summary() — sales and revenue summary\n"
            "4. revenue_by_model() — revenue by model\n"
            "5. top_customers(top_k=5) — top customers\n\n"
            "Structure: Executive Summary, Production Quality, Commercial Performance, Recommendations."
        )

    @mcp.prompt()
    def vehicle_comparison(serial_a: str, serial_b: str) -> str:
        """Diagnostic comparison of two vehicles."""
        return (
            f"Compare vehicles {serial_a} and {serial_b}:\n\n"
            f"1. compare_vehicles('{serial_a}', '{serial_b}') — parameter delta\n"
            f"2. get_area_breakdown('{serial_a}') and get_area_breakdown('{serial_b}')\n"
            f"3. Identify: parameters with the largest delta, most problematic area for each vehicle.\n"
        )
