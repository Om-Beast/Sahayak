"""The LLM never controls identity: schemas hide employee_id and calls overwrite it."""
import asyncio

from conftest import DB_URL, needs_db

from app.agent.tools import MCPToolbox

pytestmark = needs_db


def test_llm_schemas_hide_employee_id_and_salary_is_not_exposed():
    async def run():
        box = MCPToolbox(DB_URL)
        await box.start()
        try:
            names = {s["name"] for s in box.llm_schemas}
            assert names == {"get_my_profile", "get_my_leave_balance", "list_my_assets", "list_my_tickets", "create_ticket"}
            for s in box.llm_schemas:
                assert "employee_id" not in s["parameters"].get("properties", {})
            # The model tries to smuggle another employee's id; the binding wins.
            prof = await box.call("get_my_profile", {"employee_id": "E1002"}, employee_id="E1001")
            assert prof["id"] == "E1001"
            assert "pan" not in prof and "monthly_ctc" not in prof
            bad = await box.call("get_my_leave_balance", {"leave_type": "bonus"}, employee_id="E1001")
            assert "error" in bad
        finally:
            await box.close()

    asyncio.run(run())
