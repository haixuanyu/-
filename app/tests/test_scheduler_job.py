import asyncio

from app.scheduler.jobs import (
    run_report_generation_cycle,
)


async def main() -> None:
    print("=== scheduler job test start ===")

    await run_report_generation_cycle()

    print("=== scheduler job test end ===")


if __name__ == "__main__":
    asyncio.run(main())