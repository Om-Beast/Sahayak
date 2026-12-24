"""MCP server exposing the HR database (Postgres) as tools.

Run standalone:  python -m app.mcp_server.server     (stdio transport)

Least privilege by design:
  * Only explicit columns are selected. PAN and salary exist in the DB but no tool returns them.
  * Every tool is scoped to one employee_id. The helpdesk agent fills employee_id from the
    signed-in session; the LLM never sees or chooses it (see app/agent/tools.py).
"""
from __future__ import annotations

import os
import re
import asyncpg
from mcp.server.mcpserver import MCPServer

server = MCPServer(
    "sahayak-hr-db",
    instructions="Read-only HR records and IT ticketing for one employee at a time.",
)

_pool: asyncpg.Pool | None = None
_EMP_RE = re.compile(r"^E\d{4}$")
# Demo data is for the 2026 leave year; override with SAHAYAK_LEAVE_YEAR.
LEAVE_YEAR = int(os.environ.get("SAHAYAK_LEAVE_YEAR", "2026"))


async def pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        url = os.environ.get("SAHAYAK_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/helpdesk")
        url = url.replace("postgresql+asyncpg://", "postgresql://")
        _pool = await asyncpg.create_pool(url, min_size=1, max_size=4)
    return _pool


async def _check_employee(employee_id: str) -> None:
    if not _EMP_RE.match(employee_id or ""):
        raise ValueError("employee_id must look like E1234")
    p = await pool()
    if not await p.fetchval("SELECT 1 FROM employees WHERE id = $1", employee_id):
        raise ValueError(f"unknown employee {employee_id}")


@server.tool()
async def get_employee_profile(employee_id: str) -> dict:
    """Work profile of one employee: name, title, department, manager, location, join date, work email, phone."""
    await _check_employee(employee_id)
    p = await pool()
    r = await p.fetchrow(
        """SELECT e.id, e.full_name, e.title, e.department, e.location, e.join_date,
                  e.work_email, e.phone, m.full_name AS manager
           FROM employees e LEFT JOIN employees m ON m.id = e.manager_id
           WHERE e.id = $1""",
        employee_id,
    )
    d = dict(r)
    d["join_date"] = d["join_date"].isoformat()
    return d


@server.tool()
async def get_leave_balance(employee_id: str, leave_type: str = "all") -> dict:
    """Leave balance for the current year. leave_type: casual, sick, earned, comp_off or all."""
    await _check_employee(employee_id)
    if leave_type not in ("all", "casual", "sick", "earned", "comp_off"):
        raise ValueError("leave_type must be casual, sick, earned, comp_off or all")
    p = await pool()
    rows = await p.fetch(
        """SELECT leave_type, entitled, used, entitled - used AS remaining
           FROM leave_balances
           WHERE employee_id = $1 AND year = $2 AND ($3 = 'all' OR leave_type = $3)
           ORDER BY leave_type""",
        employee_id, LEAVE_YEAR, leave_type,
    )
    return {
        "year": LEAVE_YEAR,
        "balances": [
            {k: (float(v) if k != "leave_type" else v) for k, v in dict(r).items()} for r in rows
        ],
    }


@server.tool()
async def list_assets(employee_id: str) -> dict:
    """Company devices issued to the employee (asset tag, kind, model, issue date)."""
    await _check_employee(employee_id)
    p = await pool()
    rows = await p.fetch(
        "SELECT asset_tag, kind, model, issued_on FROM assets WHERE employee_id = $1 ORDER BY issued_on",
        employee_id,
    )
    return {"assets": [{**dict(r), "issued_on": r["issued_on"].isoformat()} for r in rows]}


@server.tool()
async def list_tickets(employee_id: str) -> dict:
    """The employee's helpdesk tickets, newest first."""
    await _check_employee(employee_id)
    p = await pool()
    rows = await p.fetch(
        """SELECT id, category, summary, priority, status, created_at
           FROM tickets WHERE employee_id = $1 ORDER BY created_at DESC LIMIT 20""",
        employee_id,
    )
    return {"tickets": [{**dict(r), "id": f"TKT-{r['id']:05d}", "created_at": r["created_at"].isoformat()} for r in rows]}


@server.tool()
async def create_ticket(employee_id: str, category: str, summary: str, priority: str = "medium") -> dict:
    """Open a helpdesk ticket. category: IT, HR or Facilities. priority: low, medium or high."""
    await _check_employee(employee_id)
    if category not in ("IT", "HR", "Facilities"):
        raise ValueError("category must be IT, HR or Facilities")
    if priority not in ("low", "medium", "high"):
        raise ValueError("priority must be low, medium or high")
    summary = " ".join(summary.split())[:200]
    if len(summary) < 5:
        raise ValueError("summary is too short")
    p = await pool()
    r = await p.fetchrow(
        """INSERT INTO tickets (employee_id, category, summary, priority)
           VALUES ($1, $2, $3, $4) RETURNING id, status, created_at""",
        employee_id, category, summary, priority,
    )
    return {
        "ticket_id": f"TKT-{r['id']:05d}",
        "category": category,
        "priority": priority,
        "status": r["status"],
        "summary": summary,
    }


if __name__ == "__main__":
    server.run("stdio")
