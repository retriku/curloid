"""Synchronize saved templates while keeping each user's private data in SQLite."""

import difflib
import hashlib
import json
import sqlite3
from typing import cast

from . import revision
from .git_remote import Remote
from .models import ValidationError
from .projects import project_id
from .revision import Files
from .store import Store


def _digest(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _diff(before: Files, after: Files) -> str:
    lines: list[str] = []
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        lines.extend(difflib.unified_diff(
            before.get(path, "").splitlines(True), after.get(path, "").splitlines(True),
            "before/" + path, "after/" + path, n=1000000,
        ))
    return "".join(lines)


def _link(db: sqlite3.Connection) -> tuple[str, str]:
    _ = db.execute("CREATE TABLE IF NOT EXISTS git_link (slot INTEGER PRIMARY KEY, "
                   + "remote TEXT NOT NULL, base TEXT NOT NULL)")
    return cast(tuple[str, str] | None, db.execute(
        "SELECT remote, base FROM git_link WHERE slot=1").fetchone()) or ("", "")


def _backup(db: sqlite3.Connection) -> Files:
    row = cast(tuple[str] | None, db.execute("SELECT files FROM git_backup WHERE slot=1").fetchone())
    if not row:
        raise ValidationError("No previous conflict backup")
    return cast(Files, json.loads(row[0]))


def sync(store: Store, operation: str, *, remote: str = "", message: str = "",
         confirm: str = "", resolve: str = "") -> dict[str, object]:
    """Preview a change, then require exactly the reviewed project and Git head."""
    if operation not in {"status", "share", "join", "push", "pull", "unlink", "restore"}:
        raise ValidationError("Unknown Git operation")
    if store.project_id is None:
        _ = store.names()
        store = Store(store.path, project_id=project_id(store, initialize=True))
    with store.transaction() as db:
        url, base = _link(db)
        result: dict[str, object] = dict(linked=bool(url), remote=url, state="unlinked",
                                        diff="", warnings=[], history=[], token="", done=False)
        if operation == "status" and not url:
            return result
        if operation == "unlink":
            if not url:
                raise ValidationError("Project is not linked")
            token = _digest(store.project_id, operation, url, base)
            if confirm and confirm != token:
                raise ValidationError("Link changed. Review again.")
            if confirm:
                _ = db.execute("DELETE FROM git_link")
            result.update(token=token, done=bool(confirm), linked=not confirm)
            return result
        local = revision.export(db)
        if operation == "restore":
            _ = db.execute("CREATE TABLE IF NOT EXISTS git_backup (slot INTEGER PRIMARY KEY, files TEXT)")
            backup = _backup(db)
            revision.validate(backup)
            token = _digest(store.project_id, operation, url, base, local, backup)
            if confirm and confirm != token:
                raise ValidationError("Project changed. Review again.")
            if confirm:
                revision.apply(db, backup)
                _ = db.execute("UPDATE git_backup SET files=? WHERE slot=1", (json.dumps(local),))
            result.update(token=token, diff=_diff(local, backup), done=bool(confirm))
            return result

    connecting = operation in ("share", "join")
    if connecting and url:
        raise ValidationError("Already linked. Disconnect before changing remotes.")
    if not connecting and (not url or remote):
        raise ValidationError("Use share or join to connect a repository first")
    outgoing = operation in ("share", "push")
    if outgoing:
        message = message.strip() or "Update Curloid project"
        if not message.isprintable() or len(message) > 500:
            raise ValidationError("Use a single printable commit message up to 500 characters")
    target = remote if connecting else url
    with Remote(target) as repo:
        if operation == "share" and repo.head:
            raise ValidationError("Share requires an empty repository")
        if operation != "share" and not repo.head:
            raise ValidationError("No shared project on main")
        incoming = repo.read(repo.head) if repo.head else {}
        if repo.head:
            revision.validate(incoming)
        if operation == "join" and len(local) != 1 and local != incoming:
            raise ValidationError("Join requires an empty or identical local project")
        if local == incoming:
            state = "clean"
        elif operation == "share" or base == _digest(incoming):
            state = "ahead"
        elif operation == "join" or base == _digest(local):
            state = "behind"
        else:
            state = "conflict"
        result.update(remote=target, state=state, history=repo.history())
        if operation == "status":
            # Independent edits can converge. Record the observed common content
            # so the next local edit does not produce a spurious conflict.
            if state == "clean" and base != _digest(local):
                with store.transaction() as db:
                    if _link(db) == (url, base) and revision.export(db) == local:
                        _ = db.execute("UPDATE git_link SET base=? WHERE slot=1", (_digest(local),))
            result["diff"] = _diff(local, incoming)
            return result
        if state == "conflict":
            choice = "local" if outgoing else "remote"
            if resolve != choice:
                raise ValidationError(f"Conflict. Review both versions and use --resolve {choice} "
                                      + "to replace the entire other version.")
        elif not connecting and state != ("ahead" if outgoing else "behind"):
            raise ValidationError(f"Cannot {operation} while {state}. Check Git status.")
        before, after = (incoming, local) if outgoing else (local, incoming)
        token = _digest(store.project_id, operation, target, base, repo.head, local, message, resolve)
        warnings = revision.warnings(after)
        if state == "conflict" and not outgoing:
            warnings.append("Local edits will replace the previous conflict backup. Recover with python3 -m curloid --project NAME git restore.")
        result.update(token=token, diff=_diff(before, after), warnings=warnings)
        if not confirm:
            return result
        if token != confirm:
            raise ValidationError("Preview expired. Review the current changes again.")
        # Fetches occur outside the transaction. Serialize only the approved write
        # and its link update with project edits, deletion and rename.
        with store.transaction() as db:
            if _link(db) != (url, base) or revision.export(db) != local:
                raise ValidationError("Project changed. Review again.")
            if outgoing:
                _ = repo.push(local, message)
            else:
                if state == "conflict":
                    _ = db.execute("CREATE TABLE IF NOT EXISTS git_backup (slot INTEGER PRIMARY KEY, files TEXT)")
                    _ = db.execute("INSERT OR REPLACE INTO git_backup VALUES (1, ?)", (json.dumps(local),))
                revision.apply(db, incoming)
            _ = db.execute("INSERT OR REPLACE INTO git_link VALUES (1, ?, ?)", (target, _digest(after)))
        result.update(done=True, linked=True, state="clean")
        return result


def run_cli(store: Store, action: str, remote: str, message: str, confirm: str, resolve: str) -> None:
    result = sync(store, "status" if action in ("diff", "history") else action,
                  remote=remote, message=message, confirm=confirm, resolve=resolve)
    if result["done"]:
        print(f"Git {action} completed")
        return
    print(f"Git {result['state']} {result['remote']}".strip())
    if action == "history":
        for line in cast(list[str], result["history"]):
            print(line)
    if action in ("status", "history"):
        return
    if action in ("share", "push"):
        print("Commit:", message.strip() or "Update Curloid project")
    for warning in cast(list[str], result["warnings"]):
        print(warning)
    if result["diff"]:
        print(result["diff"], end="")
    if result["token"]:
        print(f"Review this preview, then repeat the command with --confirm {result['token']}")
