"""Merge conversational JSONL locally. Upload only when given a Hub repository."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import random
import sqlite3
from tempfile import TemporaryDirectory


def validate_turn_order(chat):
    """Require an optional system prompt followed by complete user/assistant pairs."""
    first = 1 if chat[0]["role"] == "system" else 0
    for i, turn in enumerate(chat):
        expected = "system" if i < first else ("user", "assistant")[(i - first) % 2]
        if turn["role"] != expected:
            raise ValueError(f"chat[{i}]: expected role {expected}")
        if not turn["content"].strip():
            raise ValueError(f"chat[{i}]: expected non-empty content")
    if len(chat) == first or (len(chat) - first) % 2:
        raise ValueError(f"chat[{len(chat) - 1}]: expected a complete user/assistant pair")


def unique_fields(pairs):
    """Reject ambiguous objects before json.loads silently discards earlier values."""
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError(f"duplicate JSON field: {key!r}")
        row[key] = value
    return row


def read_chats(path, *, strict_roles=False):
    # Keep bad bytes until their own line, even if the text decoder reads ahead.
    with path.open(encoding="utf-8-sig", errors="surrogateescape") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                try:
                    line.encode("utf-8")
                except UnicodeEncodeError as exc:
                    raise ValueError("invalid UTF-8 input") from exc
                row = json.loads(line, object_pairs_hook=unique_fields)
                chat = row.get("chat") if isinstance(row, dict) else None
                if not isinstance(chat, list) or not chat:
                    raise ValueError("expected a non-empty 'chat' list")
                for i, turn in enumerate(chat):
                    if (not isinstance(turn, dict)
                            or not isinstance(turn.get("role"), str)
                            or not turn["role"].strip()
                            or not isinstance(turn.get("content"), str)):
                        raise ValueError(f"chat[{i}] needs a role and text content")
                if strict_roles:
                    validate_turn_order(chat)
                key = json.dumps(chat, sort_keys=True, ensure_ascii=False, allow_nan=False)
                payload = json.dumps(row, ensure_ascii=False, allow_nan=False)
                # Escaped lone surrogates can also occur in metadata outside chat.
                payload.encode("utf-8")
                fingerprint = hashlib.sha256(key.encode()).digest()
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            yield fingerprint, payload


def merge(paths, output, seed=42, limit=None, *, strict_roles=False):
    """Keep the first record for each conversation, including its metadata."""
    if limit is not None and limit < 1:
        raise ValueError("--limit must be positive")
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose another --output.")
    if not paths:
        raise ValueError("No JSONL inputs found. Use --input file1.jsonl file2.jsonl")
    rng = random.Random(seed)
    total = 0
    # Spool to disk so the full corpus never has to fit in RAM.
    with closing(sqlite3.connect("")) as db:
        db.execute("CREATE TABLE chats (key BLOB PRIMARY KEY, position INTEGER, data TEXT)")
        # Draw once per unique chat. Replaying a shard must not change a sample.
        db.create_function("next_position", 0, lambda: rng.getrandbits(63))
        for path in paths:
            for key, payload in read_chats(path, strict_roles=strict_roles):
                total += 1
                db.execute(
                    "INSERT INTO chats SELECT ?, next_position(), ? "
                    "WHERE NOT EXISTS (SELECT 1 FROM chats WHERE key = ?)",
                    (key, payload, key),
                )
        if not total:
            raise ValueError("Inputs contain no chat records")
        unique = db.total_changes
        rows = db.execute("SELECT data FROM chats ORDER BY position, key LIMIT ?",
                          (limit if limit is not None else -1,))
        # Validate every input before creating the destination. Never truncate an input.
        with output.open("x", encoding="utf-8") as stream:
            for written, (payload,) in enumerate(rows, 1):
                stream.write(payload + "\n")
    print(f"Read {total}, dropped {total - unique} duplicates, wrote {written} to {output}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset_name", nargs="?", help="Optional private Hub destination (owner/name)")
    parser.add_argument("--input", type=Path, nargs="+", help="Files to merge (default: mixed/dataset/*.jsonl)")
    parser.add_argument("--output", type=Path, help="New local JSONL file. Existing files are never replaced.")
    parser.add_argument("--seed", type=int, default=42, help="Shuffle seed (default: 42)")
    parser.add_argument("--limit", type=int, help="Sample at most this many unique conversations")
    parser.add_argument("--strict-roles", action="store_true",
                        help="Require non-empty text and user/assistant pairs after an optional system turn")
    args = parser.parse_args(argv)
    if not (args.output or args.dataset_name):
        parser.error("specify --output to save locally, or a repository name to upload")
    inputs = args.input or sorted(Path(__file__).resolve().with_name("dataset").glob("*.jsonl"))
    with TemporaryDirectory() as temp:
        output = args.output or Path(temp) / "mix.jsonl"
        try:
            merge(inputs, output, args.seed, args.limit, strict_roles=args.strict_roles)
        except (OSError, ValueError, sqlite3.Error) as exc:
            parser.error(str(exc))
        if args.dataset_name:
            try:
                from datasets import load_dataset
            except ImportError:
                parser.error("Hub upload requires the datasets package. Install with pip install datasets")
            ds = load_dataset("json", data_files=str(output), split="train")
            ds.push_to_hub(args.dataset_name, private=True)


if __name__ == "__main__":
    main()
