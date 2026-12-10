"""Resource leases at egress: per-key locks between agent sessions, ordered by Wait-Die."""

from __future__ import annotations

import hashlib
import json
import math
import os
import socket
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, TypeVar

from aura.config import (
    ResourceSettings,
    get_config,
    require_choice,
    require_int,
    require_number,
    require_str,
)
from aura.core.errors import SessionClosedError
from aura.core.payload_redaction import secret_like_key

if os.name == "nt":
    import msvcrt
else:
    import fcntl

if TYPE_CHECKING:
    from aura.core.session import Session

LeaseMode = Literal["exclusive", "shared"]
LeaseScope = Literal["call", "turn"]
ConflictPolicy = Literal["reject_with_hint", "block_and_wait"]
StaleReason = Literal["ttl_expired", "holder_dead"]
ReleaseReason = Literal["call_end", "turn_end", "session_close", "died", StaleReason]
ConflictOutcome = Literal["rejected", "died", "timed_out"]
# "gone": a peer already took the lease over, so there was nothing to release.
ReleaseOutcome = Literal["released", "gone"] | OSError
BackendOperation = Literal["acquire", "validate", "release"]
ResourceErrorKind = Literal["resource.backend_error", "resource.invalid_key"]
DenialCode = Literal["RESOURCE_LOCKED", "INVALID_RESOURCE_KEY", "RESOURCE_UNAVAILABLE"]
StepStatus = Literal["granted", "wait", "denied"]
# (priority_tier, started_at, session_id): a smaller rank is an older session.
Rank = tuple[int, float, str]

RULE_TYPE = "resource_lease"
RULE_KEYS = frozenset(
    {
        "type",
        "kind",
        "id",
        "description",
        "tool",
        "tools",
        "key_arg",
        "prefix",
        "mode",
        "ttl_seconds",
        "scope",
        "on_conflict",
    }
)
FILE_PREFIX = "file:"
STATE_KEY = "_resources"
DEFAULT_TTL_SECONDS = 30.0

LEASE_MODES: tuple[LeaseMode, ...] = ("exclusive", "shared")
LEASE_SCOPES: tuple[LeaseScope, ...] = ("call", "turn")
CONFLICT_POLICIES: tuple[ConflictPolicy, ...] = ("reject_with_hint", "block_and_wait")

_HOST = socket.gethostname()

_T = TypeVar("_T")


class Denial(dict[str, object]):
    """What a refused call returns instead of the tool's result. Agents see a plain dict."""

    def __init__(self, error: DenialCode, directive: str, **fields: object) -> None:
        super().__init__(status="denied", error=error, **fields, remedial_directive=directive)


@dataclass(frozen=True)
class LeaseRule:
    """One ``resource_lease`` rule: which tools take a lease, and on which argument."""

    tools: tuple[str, ...]
    key_arg: str
    prefix: str = ""
    mode: LeaseMode = "exclusive"
    ttl_seconds: float = DEFAULT_TTL_SECONDS
    scope: LeaseScope = "call"
    on_conflict: ConflictPolicy = "reject_with_hint"
    id: str | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> LeaseRule:
        rule_id = raw.get("id")
        where = f"resource_lease rule {rule_id!r}" if rule_id else "resource_lease rule"
        unknown = sorted(str(key) for key in raw if key not in RULE_KEYS)
        if unknown:
            raise ValueError(f"{where}: unknown keys {', '.join(unknown)}")
        tools_raw = raw.get("tools", raw.get("tool"))
        if isinstance(tools_raw, str):
            tools: tuple[str, ...] = (tools_raw,)
        elif isinstance(tools_raw, list) and all(isinstance(t, str) for t in tools_raw):
            tools = tuple(tools_raw)
        else:
            raise ValueError(f"{where}: tool or tools must name at least one tool")
        key_arg = raw.get("key_arg")
        if not tools or not isinstance(key_arg, str) or not key_arg:
            raise ValueError(f"{where}: needs tool(s) and a key_arg")
        return cls(
            tools=tools,
            key_arg=key_arg,
            prefix=require_str(f"{where}: prefix", raw.get("prefix", "")),
            mode=require_choice(f"{where}: mode", raw.get("mode", "exclusive"), LEASE_MODES),
            ttl_seconds=require_number(
                f"{where}: ttl_seconds", raw.get("ttl_seconds", DEFAULT_TTL_SECONDS), bound="> 0"
            ),
            scope=require_choice(f"{where}: scope", raw.get("scope", "call"), LEASE_SCOPES),
            on_conflict=require_choice(
                f"{where}: on_conflict",
                raw.get("on_conflict", "reject_with_hint"),
                CONFLICT_POLICIES,
            ),
            id=str(rule_id) if rule_id else None,
        )


def parse_lease_rules(rules: Iterable[Mapping[str, object]]) -> tuple[LeaseRule, ...]:
    """Parse the ``resource_lease`` rules. A tool may appear in only one of them."""
    parsed = tuple(
        LeaseRule.from_dict(rule)
        for rule in rules
        if (rule.get("type") or rule.get("kind")) == RULE_TYPE
    )
    seen: set[str] = set()
    for rule in parsed:
        repeated = seen.intersection(rule.tools)
        if repeated:
            raise ValueError(
                f"resource_lease: {', '.join(sorted(repeated))} is covered by more than one "
                "rule; a call takes one lease, so give each tool a single rule"
            )
        seen.update(rule.tools)
    return parsed


def match_lease_rule(
    rules: Iterable[LeaseRule], tool: object, skill_id: object = None
) -> LeaseRule | None:
    """The rule naming ``tool``, else the one naming ``skill_id`` (like ``allow_tools``)."""
    rules = tuple(rules)
    by_tool = next((rule for rule in rules if tool in rule.tools), None)
    if by_tool is not None or skill_id is None:
        return by_tool
    return next((rule for rule in rules if skill_id in rule.tools), None)


class InvalidLeaseKey(ValueError):
    """A ``key_arg`` value is present but can't name a resource."""


def resource_key(rule: LeaseRule, args: Mapping[str, object], project_root: Path) -> str | None:
    """Build the lease key. None when ``key_arg`` is absent or None (an optional argument)."""
    raw = args.get(rule.key_arg)
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        raise InvalidLeaseKey(
            f"{rule.key_arg} must be a string or integer, got {type(raw).__name__}"
        )
    if raw == "":
        raise InvalidLeaseKey(f"{rule.key_arg} is empty")
    value = str(raw)
    if secret_like_key(rule.key_arg):
        # Lock on a digest so the credential never reaches events or lock files.
        return f"{rule.prefix}sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:32]}"
    if rule.prefix != FILE_PREFIX:
        return f"{rule.prefix}{value}"
    try:
        path = (project_root / value).resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise InvalidLeaseKey(
            f"{rule.key_arg} is not a usable path ({type(exc).__name__})"
        ) from exc
    # The absolute path names the file whichever project root a session uses.
    return f"{FILE_PREFIX}{_fold_path(path)}"


def _fold_path(path: Path) -> str:
    # macOS/Windows treat SRC/A.py and src/a.py as one file; folding may over-lock elsewhere.
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


@dataclass
class Lease:
    """One held lease. Named ``lease_id`` because payload redaction strips ``*_token`` keys."""

    lease_id: str
    key: str
    mode: LeaseMode
    scope: LeaseScope
    session_id: str
    agent_ref: str | None
    rank: Rank
    acquired_at: float
    expires_at: float  # rolling, refreshed on reuse
    hard_expires_at: float  # acquired_at + max_ttl_seconds, never refreshed
    pid: int
    host: str

    def expires_in(self, now: float) -> float:
        return max(0.0, min(self.expires_at, self.hard_expires_at) - now)

    def expired(self, now: float) -> bool:
        return self.expires_in(now) == 0.0

    def public_fields(self, label: str) -> dict[str, object]:
        """How events show this lease; ``label`` is the key as the session displays it."""
        return {
            "resource": label,
            "lease_id": self.lease_id,
            "mode": self.mode,
            "scope": self.scope,
        }

    def holder_fields(self) -> dict[str, object]:
        """Who holds this lease, as events and hints show it."""
        return {"held_by_agent": self.agent_ref, "held_by_session": self.session_id}

    def to_json(self) -> dict[str, object]:
        return {
            "lease_id": self.lease_id,
            "key": self.key,
            "mode": self.mode,
            "scope": self.scope,
            "session_id": self.session_id,
            "agent_ref": self.agent_ref,
            "rank": list(self.rank),
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
            "hard_expires_at": self.hard_expires_at,
            "pid": self.pid,
            "host": self.host,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, object]) -> Lease:
        rank = raw.get("rank")
        if not isinstance(rank, list) or len(rank) != 3:
            raise ValueError(f"lock file rank must be a 3-item list, got {rank!r}")
        agent_ref = raw.get("agent_ref")
        return cls(
            lease_id=require_str("lock file lease_id", raw.get("lease_id")),
            key=require_str("lock file key", raw.get("key")),
            mode=require_choice("lock file mode", raw.get("mode"), LEASE_MODES),
            scope=require_choice("lock file scope", raw.get("scope"), LEASE_SCOPES),
            session_id=require_str("lock file session_id", raw.get("session_id")),
            agent_ref=None if agent_ref is None else require_str("lock file agent_ref", agent_ref),
            rank=(
                require_int("lock file rank tier", rank[0]),
                require_number("lock file rank", rank[1]),
                require_str("lock file rank", rank[2]),
            ),
            acquired_at=require_number("lock file acquired_at", raw.get("acquired_at")),
            expires_at=require_number("lock file expires_at", raw.get("expires_at")),
            hard_expires_at=require_number("lock file hard_expires_at", raw.get("hard_expires_at")),
            pid=require_int("lock file pid", raw.get("pid")),
            host=require_str("lock file host", raw.get("host")),
        )


@dataclass(frozen=True)
class LeaseRequest:
    key: str
    mode: LeaseMode
    scope: LeaseScope
    ttl_seconds: float
    session_id: str
    agent_ref: str | None
    rank: Rank

    def new_lease(self, now: float, max_ttl_seconds: float) -> Lease:
        return Lease(
            lease_id=f"lease_{uuid.uuid4().hex[:12]}",
            key=self.key,
            mode=self.mode,
            scope=self.scope,
            session_id=self.session_id,
            agent_ref=self.agent_ref,
            rank=self.rank,
            acquired_at=now,
            expires_at=now + self.ttl_seconds,
            hard_expires_at=now + max_ttl_seconds,
            pid=os.getpid(),
            host=_HOST,
        )


@dataclass(frozen=True)
class Granted:
    lease: Lease
    reentrant: bool
    stale: list[tuple[Lease, StaleReason]]


@dataclass(frozen=True)
class Blocked:
    """Wait-Die verdict: an older requester may ``wait``, a younger one must ``die``."""

    outcome: Literal["wait", "die"]
    holders: list[Lease]  # other sessions' leases, oldest first
    stale: list[tuple[Lease, StaleReason]]


Decision = Granted | Blocked


class LeaseBackend(Protocol):
    def locked(self, key: str) -> AbstractContextManager[list[Lease]]:
        """Hold the key's mutex and yield its holder list. Mutations persist on exit."""
        ...


class MemoryBackend:
    """Leases shared by every session in this process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._holders: dict[str, list[Lease]] = {}

    @contextmanager
    def locked(self, key: str) -> Iterator[list[Lease]]:
        with self._lock:
            holders = self._holders.setdefault(key, [])
            try:
                yield holders
            finally:
                if not holders:
                    self._holders.pop(key, None)


class FileBackend:
    """Leases shared across processes through ``<root>/<sha256(key)>.json``.

    Each key has a ``.lock`` file held with an OS lock while its holders are read and
    written. The OS drops the lock when the holder exits, so a crash can't wedge a key.
    """

    def __init__(self, root: Path, *, mutex_timeout_seconds: float = 5.0) -> None:
        self._root = root
        self._mutex_timeout_seconds = mutex_timeout_seconds

    def paths(self, key: str) -> tuple[Path, Path]:
        """The (lock file, data file) pair for ``key``."""
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self._root / f"{digest}.lock", self._root / f"{digest}.json"

    @contextmanager
    def locked(self, key: str) -> Iterator[list[Lease]]:
        lock_path, data_path = self.paths(key)
        # Never deleted: unlinking it would let two processes lock different inodes.
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            self._acquire_mutex(fd, lock_path)
            try:
                holders, previous = self._read(data_path)
                yield holders
                self._write(data_path, key, holders, previous)
            finally:
                _unlock_file(fd)
        finally:
            os.close(fd)

    def _acquire_mutex(self, fd: int, path: Path) -> None:
        deadline = time.monotonic() + self._mutex_timeout_seconds
        while not _try_lock_file(fd):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for lease mutex {path}")
            time.sleep(0.005)

    @staticmethod
    def _read(path: Path) -> tuple[list[Lease], str | None]:
        """Read holders, dropping anything unreadable instead of failing the key forever.

        Also returns the text read, None when there was no file or it was set aside. A file
        with bad content is kept next to it as ``<name>.corrupt`` for inspection.
        """
        text: str | None = None
        try:
            text = path.read_text(encoding="utf-8")
            data = json.loads(text)
        except FileNotFoundError:
            return [], None
        except ValueError:  # bad JSON or bad encoding
            data = None
        entries = data.get("holders") if isinstance(data, dict) else None
        holders: list[Lease] = []
        corrupt = not isinstance(entries, list)
        for entry in entries if isinstance(entries, list) else []:
            try:
                holders.append(Lease.from_json(entry))
            except (ValueError, AttributeError):  # AttributeError: entry is not a mapping
                corrupt = True
        if corrupt:
            os.replace(path, path.with_name(f"{path.name}.corrupt"))
            return holders, None
        return holders, text

    @staticmethod
    def _write(path: Path, key: str, holders: list[Lease], previous: str | None) -> None:
        """Write ``holders`` back, skipping the write when nothing changed."""
        if not holders:
            if previous is not None:
                path.unlink(missing_ok=True)
            return
        body = json.dumps({"key": key, "holders": [lease.to_json() for lease in holders]})
        if body == previous:
            return
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise


if os.name == "nt":

    def _try_lock_file(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock_file(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:

    def _try_lock_file(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock_file(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


_MEMORY_BACKEND = MemoryBackend()


def _holder_alive(lease: Lease) -> bool:
    # On Windows os.kill() terminates the target, so there the TTL decides.
    if lease.pid == os.getpid() or lease.host != _HOST or os.name == "nt":
        return True
    try:
        os.kill(lease.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _stale_reason(lease: Lease, now: float) -> StaleReason | None:
    if lease.expired(now):
        return "ttl_expired"
    if not _holder_alive(lease):
        return "holder_dead"
    return None


class ResourceArbitrator:
    def __init__(self, backend: LeaseBackend, *, max_ttl_seconds: float) -> None:
        self._backend = backend
        self._max_ttl_seconds = max_ttl_seconds

    def try_acquire(self, req: LeaseRequest, now: float) -> Decision:
        with self._backend.locked(req.key) as holders:
            stale = [(h, reason) for h in holders if (reason := _stale_reason(h, now))]
            stale_ids = {h.lease_id for h, _ in stale}
            holders[:] = [h for h in holders if h.lease_id not in stale_ids]
            mine = next((h for h in holders if h.session_id == req.session_id), None)
            others = sorted(
                (h for h in holders if h.session_id != req.session_id), key=lambda h: h.rank
            )
            if mine is not None and (
                mine.mode == "exclusive" or req.mode == "shared" or not others
            ):
                # Re-entrant: refresh, upgrading shared -> exclusive when nobody else holds it.
                if req.mode == "exclusive":
                    mine.mode = "exclusive"
                if req.scope == "turn":
                    mine.scope = "turn"
                mine.expires_at = now + req.ttl_seconds
                return Granted(lease=mine, reentrant=True, stale=stale)
            if not others or (req.mode == "shared" and all(o.mode == "shared" for o in others)):
                lease = req.new_lease(now, self._max_ttl_seconds)
                holders.append(lease)
                return Granted(lease=lease, reentrant=False, stale=stale)
            older = all(req.rank < other.rank for other in others)
            return Blocked(outcome="wait" if older else "die", holders=others, stale=stale)

    def validate(self, lease: Lease, now: float) -> bool:
        with self._backend.locked(lease.key) as holders:
            return any(h.lease_id == lease.lease_id and not h.expired(now) for h in holders)

    def release(self, lease: Lease) -> bool:
        with self._backend.locked(lease.key) as holders:
            kept = [h for h in holders if h.lease_id != lease.lease_id]
            removed = len(kept) < len(holders)
            holders[:] = kept
            return removed


@dataclass
class ResourceState:
    """Per-session lease state, stored in ``session.state[STATE_KEY]``."""

    rules: tuple[LeaseRule, ...]
    rank: Rank
    arbitrator: ResourceArbitrator
    settings: ResourceSettings
    project_root: Path
    held: dict[str, Lease] = field(default_factory=dict)  # lease_id -> lease
    in_use: dict[str, int] = field(default_factory=dict)  # lease_id -> calls running on it
    release_when_idle: dict[str, ReleaseReason] = field(default_factory=dict)
    conflict_times: dict[str, list[float]] = field(default_factory=dict)  # key -> times
    # Guards held, in_use and release_when_idle, and makes grant/release atomic per session.
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def begin_use(self, lease: Lease) -> None:
        """Count a call running on ``lease``. A new grant cancels a pending release."""
        self.held[lease.lease_id] = lease
        self.add_use(lease.lease_id)
        self.release_when_idle.pop(lease.lease_id, None)

    def add_use(self, lease_id: str) -> None:
        self.in_use[lease_id] = self.in_use.get(lease_id, 0) + 1

    def end_use(self, lease: Lease) -> ReleaseReason | None:
        """Uncount a call. Returns why to release the lease now, or None to keep it."""
        lease_id = lease.lease_id
        remaining = self.in_use.pop(lease_id, 0) - 1
        if remaining > 0:
            self.in_use[lease_id] = remaining
            return None
        current = self.held.get(lease_id)
        if current is None:
            return None
        reason = self.release_when_idle.pop(lease_id, None)
        if reason is None and current.scope == "call":
            reason = "call_end"
        if reason is not None:
            del self.held[lease_id]
        return reason

    def forget(self, lease_id: str) -> None:
        self.held.pop(lease_id, None)
        self.release_when_idle.pop(lease_id, None)

    def release(self, lease: Lease) -> ReleaseOutcome:
        """Release from the backend. Call with ``lock`` held.

        On a backend error the lease stays in ``held``, so the next release (turn end or
        close) retries it; if that fails too, the lease expires by TTL.
        """
        try:
            return "released" if self.arbitrator.release(lease) else "gone"
        except OSError as exc:
            self.held[lease.lease_id] = lease
            return exc

    def label(self, key: str) -> str:
        """How events and hints show ``key``: a file path relative to this session's project."""
        root = f"{FILE_PREFIX}{_fold_path(self.project_root).rstrip('/')}/"
        return f"{FILE_PREFIX}{key[len(root):]}" if key.startswith(root) else key

    def summary(self) -> dict[str, object]:
        return {
            "rules": len(self.rules),
            "tools": sorted({tool for rule in self.rules for tool in rule.tools}),
            "backend": self.settings.backend,
        }


def attach_resource_state(session: Session) -> ResourceState | None:
    """Parse lease rules at session open. Returns None when the session declares none."""
    rules = parse_lease_rules(session.rules)
    if not rules:
        return None
    cfg = get_config()
    settings = cfg.resource_settings()
    backend: LeaseBackend = (
        _MEMORY_BACKEND if settings.backend == "memory" else FileBackend(cfg.locks_dir())
    )
    state = ResourceState(
        rules=rules,
        rank=(0, time.time(), session.session_id),
        arbitrator=ResourceArbitrator(backend, max_ttl_seconds=settings.max_ttl_seconds),
        settings=settings,
        project_root=(cfg.project_dir or Path.cwd()).resolve(),
    )
    session.state[STATE_KEY] = state
    return state


def resource_state(session: Session) -> ResourceState | None:
    state = session.state.get(STATE_KEY)
    return state if isinstance(state, ResourceState) else None


def _emit_released(
    session: Session,
    state: ResourceState,
    lease: Lease,
    reason: ReleaseReason,
    *,
    outcome: ReleaseOutcome = "released",
    span_id: str | None = None,
    step_id: str | None = None,
) -> None:
    """Emit ``resource.released``.

    ``resource.lost`` instead when the lease was already gone (a peer took it over while it was
    ours), and ``resource.backend_error`` when the backend errored.
    """
    if not session.is_open:
        return  # a call can outlive its session; the spine is closed by then
    payload = {
        **lease.public_fields(state.label(lease.key)),
        "reason": reason,
        **lease.holder_fields(),
    }
    if isinstance(outcome, OSError):
        payload["operation"] = "release"
        _emit_resource_error(
            session, "resource.backend_error", payload, outcome, span_id=span_id, step_id=step_id
        )
    else:
        kind = "resource.lost" if outcome == "gone" else "resource.released"
        session.emit(kind, payload, span_id=span_id, step_id=step_id)


def _emit_resource_error(
    session: Session,
    kind: ResourceErrorKind,
    details: Mapping[str, object],
    exc: Exception,
    *,
    span_id: str | None = None,
    step_id: str | None = None,
) -> None:
    """Emit a resource error event: ``details`` plus the exception as ``error``."""
    if session.is_open:
        session.emit(
            kind,
            {**details, "error": f"{type(exc).__name__}: {exc}"},
            span_id=span_id,
            step_id=step_id,
        )


def release_session(
    session: Session, *, scope: LeaseScope | None = None, reason: ReleaseReason
) -> list[str]:
    """Release this session's leases (all, or one scope). Returns labels of those released now.

    A lease that a running call still uses is released when that call returns.
    """
    state = resource_state(session)
    if state is None:
        return []
    outcomes: list[tuple[Lease, ReleaseOutcome]] = []
    with state.lock:
        for lease in list(state.held.values()):
            if scope is not None and lease.scope != scope:
                continue
            if state.in_use.get(lease.lease_id, 0) > 0:
                state.release_when_idle[lease.lease_id] = reason
                continue
            del state.held[lease.lease_id]
            outcomes.append((lease, state.release(lease)))
    for lease, outcome in outcomes:
        _emit_released(session, state, lease, reason, outcome=outcome)
    return [state.label(lease.key) for lease, outcome in outcomes if outcome == "released"]


def begin_egress_lease(
    session: Session,
    payload: Mapping[str, object],
    *,
    span_id: str,
    step_id: str | None,
) -> CallLease:
    """Return the lease handler for this tool call: a ``NoLease`` when it needs no lease."""
    state = resource_state(session)
    if state is None:
        return NoLease()
    tool = payload.get("tool")
    rule = match_lease_rule(state.rules, tool, payload.get("skill_id"))
    if rule is None:
        return NoLease()
    args = payload.get("args")
    rule_info: dict[str, object] = {"tool": tool, "key_arg": rule.key_arg, "rule_id": rule.id}
    try:
        key = resource_key(rule, args if isinstance(args, Mapping) else {}, state.project_root)
    except InvalidLeaseKey as exc:
        _emit_resource_error(
            session, "resource.invalid_key", rule_info, exc, span_id=span_id, step_id=step_id
        )
        return NoLease(
            Denial(
                "INVALID_RESOURCE_KEY",
                f"{exc}. Pass {rule.key_arg} as one non-empty string or integer naming the "
                "resource, then retry.",
                key_arg=rule.key_arg,
            )
        )
    if key is None:
        session.emit("resource.skipped", rule_info, span_id=span_id, step_id=step_id)
        return NoLease()
    request = LeaseRequest(
        key=key,
        mode=rule.mode,
        scope=rule.scope,
        ttl_seconds=rule.ttl_seconds,
        session_id=session.session_id,
        agent_ref=session.profile.agent_ref,
        rank=state.rank,
    )
    return EgressLease(session, state, rule, request, tool=tool, span_id=span_id, step_id=step_id)


class EgressLease:
    """Lease handling for one guarded tool call: acquire, re-check, release."""

    def __init__(
        self,
        session: Session,
        state: ResourceState,
        rule: LeaseRule,
        request: LeaseRequest,
        *,
        tool: object,
        span_id: str,
        step_id: str | None,
    ) -> None:
        self._session = session
        self._state = state
        self._rule = rule
        self._request = request
        self._tool = tool
        self._span_id = span_id
        self._step_id = step_id
        self._started = time.monotonic()
        self._deadline = self._started + state.settings.max_wait_seconds
        self._lease: Lease | None = None
        self.denial: Denial | None = None

    @property
    def poll_interval_seconds(self) -> float:
        return self._state.settings.poll_interval_seconds

    @property
    def _label(self) -> str:
        return self._state.label(self._request.key)

    @property
    def may_block(self) -> bool:
        """True when backend calls can wait on another process's lock file."""
        return self._state.settings.backend == "file"

    def step(self) -> StepStatus:
        """Try once. On ``wait`` the caller sleeps and calls again; on ``denied`` see ``denial``."""
        if not self._session.is_open:
            raise SessionClosedError(self._session.session_id)  # closed while waiting
        state = self._state
        try:
            with state.lock:
                decision = state.arbitrator.try_acquire(self._request, time.time())
                for lease, _ in decision.stale:
                    state.forget(lease.lease_id)
                if isinstance(decision, Granted):
                    state.begin_use(decision.lease)
                    self._lease = decision.lease
        except OSError as exc:
            self.denial = self._backend_error("acquire", exc)
            return "denied"
        self._log_stale(decision.stale)
        if isinstance(decision, Granted):
            self._emit_acquired(decision)
            return "granted"
        blocking = self._rule.on_conflict == "block_and_wait"
        if blocking and decision.outcome == "wait" and time.monotonic() < self._deadline:
            return "wait"
        outcome: ConflictOutcome
        if not blocking:
            outcome = "rejected"
        elif decision.outcome == "die":
            outcome = "died"
        else:
            outcome = "timed_out"
        self.denial = self._conflict(decision, outcome)
        return "denied"

    def recheck(self) -> Denial | None:
        """After secrets are injected, confirm the lease is still ours. Returns a hint if not."""
        lease = self._lease
        if lease is None:
            return None
        try:
            if self._state.arbitrator.validate(lease, time.time()):
                return None
        except OSError as exc:
            return self._backend_error("validate", exc)  # finish() still ends the use
        with self._state.lock:
            self._lease = None
            self._state.end_use(lease)
            self._state.forget(lease.lease_id)
            self._state.release(lease)
        _emit_released(
            self._session,
            self._state,
            lease,
            "ttl_expired",
            outcome="gone",
            span_id=self._span_id,
            step_id=self._step_id,
        )
        return Denial(
            "RESOURCE_LOCKED",
            f"Your lease on {self._label} expired before the tool ran, so the call was not "
            "executed. Retry the call.",
            resource=self._label,
            lease_lost=True,
        )

    def finish(self) -> None:
        """End this call's use of the lease, releasing it if this was the last call on it."""
        with self._state.lock:
            lease, self._lease = self._lease, None
        if lease is not None:
            self._end_use(lease)

    def run_in_worker(self, fn: Callable[..., _T], *args: object) -> _T | None:
        """Run a sync tool on a worker thread, which holds its own use of the lease.

        An await that times out can then finish() without releasing the lease while the
        tool still runs. If the call already gave up, the tool is not started.
        """
        with self._state.lock:
            lease = self._lease
            if lease is None:
                return None
            self._state.add_use(lease.lease_id)
        try:
            return fn(*args)
        finally:
            self._end_use(lease)

    def _end_use(self, lease: Lease) -> None:
        with self._state.lock:
            reason = self._state.end_use(lease)
            if reason is None:
                return
            outcome = self._state.release(lease)
        _emit_released(
            self._session,
            self._state,
            lease,
            reason,
            outcome=outcome,
            span_id=self._span_id,
            step_id=self._step_id,
        )

    def _emit_acquired(self, decision: Granted) -> None:
        lease = decision.lease
        self._emit(
            "resource.acquired",
            {
                **lease.public_fields(self._label),
                "tool": self._tool,
                "ttl_seconds": self._request.ttl_seconds,
                "reentrant": decision.reentrant,
                "waited_seconds": round(time.monotonic() - self._started, 3),
            },
        )

    def _log_stale(self, stale: list[tuple[Lease, StaleReason]]) -> None:
        for lease, reason in stale:
            _emit_released(
                self._session,
                self._state,
                lease,
                reason,
                span_id=self._span_id,
                step_id=self._step_id,
            )

    def _conflict(self, decision: Blocked, outcome: ConflictOutcome) -> Denial:
        settings = self._state.settings
        key = self._request.key
        now = time.time()
        recent = [
            t
            for t in self._state.conflict_times.get(key, [])
            if now - t < settings.escalation_window_seconds
        ]
        recent.append(now)
        escalate = len(recent) >= settings.escalation_threshold
        # Start a fresh window after escalating, so the next threshold conflicts fire again.
        self._state.conflict_times[key] = [] if escalate else recent

        label = self._label
        holder = decision.holders[0]
        expires_in = math.ceil(max(h.expires_in(now) for h in decision.holders))
        peer = holder.agent_ref or holder.session_id
        directive = (
            f"Resource {label} is locked by peer agent {peer}. Work on something else and "
            f"retry after the lease expires (about {expires_in}s)."
        )
        fields = {"resource": label, **holder.holder_fields(), "expires_in_seconds": expires_in}
        released: list[str] = []
        if outcome == "died":
            released = release_session(self._session, reason="died")
            directive += " Your other leases were released to avoid a deadlock."
            fields["released_resources"] = released
        self._emit(
            "resource.conflict",
            {
                **fields,
                "tool": self._tool,
                "requested_mode": self._request.mode,
                "holder_mode": holder.mode,
                "on_conflict": self._rule.on_conflict,
                "outcome": outcome,
                "conflict_count": len(recent),
                "escalate": escalate,
                "released_resources": released,
            },
        )
        return Denial("RESOURCE_LOCKED", directive, **fields)

    def _backend_error(self, operation: BackendOperation, exc: OSError) -> Denial:
        key = self._label
        _emit_resource_error(
            self._session,
            "resource.backend_error",
            {"resource": key, "tool": self._tool, "operation": operation},
            exc,
            span_id=self._span_id,
            step_id=self._step_id,
        )
        return Denial(
            "RESOURCE_UNAVAILABLE",
            f"The lock backend could not {operation} the lease on {key} "
            f"({type(exc).__name__}). Retry shortly.",
            resource=key,
        )

    def _emit(self, kind: str, payload: dict[str, object]) -> None:
        self._session.emit(kind, payload, span_id=self._span_id, step_id=self._step_id)


class NoLease:
    """Stands in for ``EgressLease`` when a call takes no lease, or is denied before trying."""

    poll_interval_seconds = 0.0
    may_block = False

    def __init__(self, denial: Denial | None = None) -> None:
        self.denial = denial

    def step(self) -> StepStatus:
        return "granted" if self.denial is None else "denied"

    def recheck(self) -> Denial | None:
        return None

    def finish(self) -> None:
        return None

    def run_in_worker(self, fn: Callable[..., _T], *args: object) -> _T:
        return fn(*args)


CallLease = EgressLease | NoLease
