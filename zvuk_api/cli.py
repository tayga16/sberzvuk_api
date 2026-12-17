from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from typing import Sequence

from .client import DeviceLimitExceeded, ZvukClient, ZvukError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Project Senko Flower SDK for Zvuk")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("operations", help="list the bundled GraphQL operations")
    commands.add_parser("profile", help="verify the account supplied via ZVUK_BROWSER_TOKEN")
    search = commands.add_parser("search", help="search for tracks and artists")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=30)
    commands.add_parser("track", help="get track details").add_argument("id")
    commands.add_parser("artist", help="get an artist profile").add_argument("id")
    commands.add_parser("wave", help="get the personal wave")
    commands.add_parser("recent", help="get recently played items")
    commands.add_parser("favorites", help="get a page of favorite tracks").add_argument("--after")
    favorite = commands.add_parser("favorite", help="add or remove a favorite track")
    favorite.add_argument("action", choices=("add", "remove"))
    favorite.add_argument("id")
    commands.add_parser("lyrics", help="get the lyrics for a track").add_argument("id")
    commands.add_parser("stream", help="resolve a track's playable stream").add_argument("id")
    return parser


def _run(client: ZvukClient, args: argparse.Namespace) -> object:
    match args.command:
        case "operations":
            return client.list_operations()
        case "profile":
            client.verify_account()
            return {"signed_in": True}
        case "search":
            return client.search(args.query, args.limit)
        case "track":
            return client.track(args.id)
        case "artist":
            return client.artist_profile(args.id)
        case "wave":
            return client.personal_wave()
        case "recent":
            return [asdict(item) for item in client.listening_items()]
        case "favorites":
            items, cursor = client.favorites(after=args.after)
            return {"items": items, "next_cursor": cursor}
        case "favorite":
            favorite = args.action == "add"
            client.set_favorite(args.id, favorite)
            return {"id": args.id, "favorite": favorite}
        case "lyrics":
            return [asdict(line) for line in client.lyrics(args.id)]
        case "stream":
            return asdict(client.stream_for(args.id))
        case _:
            raise ValueError(f"Unknown command: {args.command}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        result = _run(ZvukClient(), args)
    except DeviceLimitExceeded:
        print("Zvuk reached the account's device limit.", file=sys.stderr)
        return 1
    except (ZvukError, OSError, ValueError) as error:
        print(f"Zvuk SDK: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0
