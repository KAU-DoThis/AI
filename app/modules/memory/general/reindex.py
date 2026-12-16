"""Explicit offline maintenance for an existing GeneralMemory schema."""
import argparse
import asyncio

from app.core.settings import Settings
from app.modules.memory.factory import create_general_memory


async def rebuild(settings: Settings, user_id: int | None):
    if not settings.general_memory_enabled:
        raise ValueError("Set GENERAL_MEMORY_ENABLED=true for the target database")
    service = create_general_memory(settings.model_copy(update={"memory_db_auto_create": False}))
    try:
        await service.start()
        users = await service.run(service.repository.users)
        if user_id is not None:
            if user_id not in users:
                raise ValueError("Unknown owner")
            users = [user_id]
        for owner in users:
            await service.rebuild_user(owner)
        return len(users)
    finally:
        await service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--all", action="store_true")
    choice.add_argument("--user-id", type=int)
    args = parser.parse_args()
    try:
        count = asyncio.run(rebuild(Settings.from_env(), args.user_id))
    except Exception as exc:
        parser.exit(1, f"Index rebuild failed ({type(exc).__name__})\n")
    print(f"Rebuilt indexes for {count} owner(s)")


if __name__ == "__main__":
    main()
