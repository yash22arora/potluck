"""Set up a household from the command line. There is no sign-up page on
purpose: one container serves one flat, and whoever runs it creates the group.

    uv run python -m potluck.scripts.group create "Flat 4B" Yash Rohan Meera
    uv run python -m potluck.scripts.group list
    uv run python -m potluck.scripts.group add <invite> Kabir
    uv run python -m potluck.scripts.group reset <invite> Rohan

`create` and `list` print the room link to share in the flat's own chat.
"""

import asyncio
import sys

from sqlalchemy import select

from potluck.config import get_settings
from potluck.db.models import Group, Person
from potluck.db.session import dispose_engine, get_sessionmaker
from potluck.room import service
from potluck.room.permissions import Role

USAGE = __doc__


def _link(group: Group) -> str:
    base = (get_settings().public_base_url or "http://localhost:8000").rstrip("/")
    return f"{base}/r/{group.invite_code}"


async def run(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(USAGE)
        return 0
    command, args = argv[0], argv[1:]

    async with get_sessionmaker()() as session:
        if command == "create" and len(args) >= 2:
            group = await service.create_group(session, args[0], args[1:])
            print(f"Created {group.name} with {', '.join(args[1:])}.")
            print(f"Room link (share it in the flat's chat only): {_link(group)}")
            return 0

        if command == "list":
            groups = (await session.scalars(select(Group).order_by(Group.id))).all()
            if not groups:
                print("No groups yet. Create one: make group c='create \"Flat 4B\" Yash Rohan'")
            for group in groups:
                people = await service.pickable_people(session, group.id)
                names = ", ".join(
                    f"{p.display_name}{'' if p.role == Role.FLATMATE else ' (guest)'}"
                    f"{' ✓' if p.device_key_hash else ''}"
                    for p in people
                )
                print(f"{group.name}: {names}\n  {_link(group)}")
            return 0

        if command in {"add", "reset"} and len(args) == 2:
            group = await service.group_by_invite(session, args[0])
            if command == "add":
                await service.add_person(session, group, args[1], Role.FLATMATE)
                await session.commit()
                print(f"Added {args[1]} to {group.name}.")
                return 0
            person = await session.scalar(
                select(Person).where(Person.group_id == group.id, Person.display_name == args[1])
            )
            if person is None:
                print(f"No one called {args[1]} in {group.name}.", file=sys.stderr)
                return 1
            person.device_key_hash = None
            person.claimed_at = None
            await session.commit()
            print(f"{args[1]} can now claim their name from any phone.")
            return 0

    print(USAGE, file=sys.stderr)
    return 2


async def _main() -> int:
    try:
        return await run(sys.argv[1:])
    except service.RoomError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await dispose_engine()


def main() -> None:
    sys.exit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
