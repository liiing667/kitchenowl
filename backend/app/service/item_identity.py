"""Framework-independent rules for item identity merges and historical aliases.

A product merge is represented as a directed identity edge from the retired
source item to the surviving target/canonical item.  Edges must point toward
the current canonical item and must never form a cycle.  Keeping these rules
in a stdlib-only module lets the Flask/SQLAlchemy layer, unit tests, and the
offline end-to-end flow use exactly the same identity semantics.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence


WHITESPACE_RE = re.compile(r"\s+", re.UNICODE)
MAX_IDENTITY_HOPS = 128


class ItemIdentityError(ValueError):
    """Base class for invalid item identity graphs."""


class ItemAlreadyMergedError(ItemIdentityError):
    """The source identity already has a merge edge."""


class ItemIdentityCycleError(ItemIdentityError):
    """Adding the requested merge would create an alias cycle."""

    def __init__(self, message: str, cycle: Sequence[int] | None = None) -> None:
        super().__init__(message)
        self.cycle: tuple[int, ...] = tuple(cycle or ())


def normalize_product_name(value: Any) -> str:
    """Return the identity key for a product spelling.

    Unicode compatibility forms and all whitespace are ignored.  The original
    spelling remains stored in ``ItemAlias.source_name`` for traceability.
    Case is not folded here; :func:`same_product_name` compares case-folded
    keys.
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    return WHITESPACE_RE.sub("", text).strip()


def same_product_name(left: Any, right: Any) -> bool:
    """Return whether two spellings differ only by whitespace and case."""
    return (
        normalize_product_name(left).casefold()
        == normalize_product_name(right).casefold()
    )


@dataclass(frozen=True, slots=True)
class AliasEdge:
    """One directed ``source_item_id -> target_item_id`` alias edge."""

    source_item_id: int
    target_item_id: int

    @classmethod
    def from_record(cls, record: Any) -> "AliasEdge":
        if isinstance(record, AliasEdge):
            return record

        if isinstance(record, Mapping):
            source = record.get("source_item_id", record.get("source_id"))
            target = record.get("target_item_id", record.get("target_id"))
        else:
            source, target = record[0], record[1]

        if source is None or target is None:
            raise ItemIdentityError("Alias edge requires both item ids")
        return cls(int(source), int(target))


def alias_parent_map(edges: Iterable[Any]) -> dict[int, int]:
    """Return the current outgoing target for every retired identity."""
    parent: dict[int, int] = {}
    for raw_edge in edges:
        edge = AliasEdge.from_record(raw_edge)
        parent[edge.source_item_id] = edge.target_item_id
    return parent


def resolve_identity(edges: Iterable[Any], item_id: int) -> tuple[int, list[int]]:
    """Follow alias edges to the canonical item id.

    Returns ``(canonical_id, chain_including_start_and_root)``.  Raises
    :class:`ItemIdentityCycleError` if an existing graph contains a cycle.
    """
    parent = alias_parent_map(edges)
    current = int(item_id)
    chain = [current]
    seen: set[int] = set()

    while current in parent:
        if current in seen:
            cycle_start = chain.index(current)
            cycle = tuple(chain[cycle_start:] + [current])
            raise ItemIdentityCycleError(
                f"Item alias graph contains a cycle at item {current}",
                cycle,
            )
        seen.add(current)
        current = parent[current]
        chain.append(current)

        if len(chain) > MAX_IDENTITY_HOPS:
            raise ItemIdentityCycleError(
                f"Item alias chain exceeds {MAX_IDENTITY_HOPS} hops",
                tuple(chain[-MAX_IDENTITY_HOPS:]),
            )

    return current, chain


def would_create_cycle(
    edges: Iterable[Any], source_item_id: int, target_item_id: int
) -> bool:
    """Return whether adding ``source -> target`` would close a cycle."""
    source = int(source_item_id)
    target = int(target_item_id)
    if source == target:
        return True

    _, target_chain = resolve_identity(edges, target)
    return source in target_chain


def ensure_merge_allowed(
    edges: Iterable[Any], source_item_id: int, target_item_id: int
) -> None:
    """Validate a proposed directed merge before mutating the database.

    The existing HTTP convention is ``POST /api/item/<target_id>`` with
    ``merge_item_id=<source_id>``; the new alias edge is therefore
    ``source_id -> target_id``.
    """
    source = int(source_item_id)
    target = int(target_item_id)
    if source == target:
        raise ItemIdentityError("An item cannot be merged into itself")

    parent = alias_parent_map(edges)
    existing_target = parent.get(source)
    if existing_target is not None:
        if existing_target == target:
            raise ItemAlreadyMergedError(
                f"Item {source} has already been merged into item {target}"
            )
        raise ItemAlreadyMergedError(
            f"Item {source} has already been merged into item {existing_target}"
        )

    if would_create_cycle(edges, source, target):
        _, target_chain = resolve_identity(edges, target)
        cycle = tuple(target_chain + [target])
        cycle_text = " -> ".join(str(node) for node in cycle)
        raise ItemIdentityCycleError(
            f"Reversing this merge would create an alias cycle: {cycle_text}",
            cycle,
        )


def assert_graph_acyclic(edges: Iterable[Any]) -> None:
    """Validate every stored alias chain."""
    parent = alias_parent_map(edges)
    for item_id in parent:
        resolve_identity(edges, item_id)


def _record_value(record: Any, *names: str, default: Any = None) -> Any:
    """Read a value from a mapping or ORM-style object using candidate names."""
    if record is None:
        return default

    if isinstance(record, Mapping):
        for name in names:
            if name in record and record[name] is not None:
                return record[name]
        return default

    for name in names:
        value = getattr(record, name, None)
        if value is not None:
            return value
    return default


def classify_product_name(
    name: Any,
    active_items: Iterable[Any],
    aliases: Iterable[Any] = (),
) -> dict[str, Any] | None:
    """Classify a free-text product spelling to its current canonical item.

    Active catalog names are checked first.  Historical alias spellings are
    then resolved through the acyclic identity graph.
    """
    normalized_query = normalize_product_name(name)
    if not normalized_query:
        return None

    active_list = list(active_items)
    active_by_id: dict[int, Any] = {}
    for item in active_list:
        item_id = _record_value(item, "id", "item_id")
        if item_id is not None:
            active_by_id[int(item_id)] = item

        item_name = _record_value(item, "name")
        if item_name is not None and same_product_name(item_name, name):
            item_id_value = int(item_id) if item_id is not None else None
            return {
                "item_id": item_id_value,
                "canonical_item_id": item_id_value,
                "canonical_name": item_name,
                "matched_name": item_name,
                "match_type": "active_name",
                "alias_source_item_id": None,
            }

    alias_list = list(aliases)
    matching_aliases: list[Any] = []
    for alias in alias_list:
        alias_name = _record_value(alias, "source_name", "alias_name", "name")
        if alias_name is not None and same_product_name(alias_name, name):
            matching_aliases.append(alias)

    # Newer aliases are usually the most relevant when several spellings exist.
    for alias in reversed(matching_aliases):
        source_id = _record_value(alias, "source_item_id", "source_id")
        if source_id is None:
            continue

        canonical_id, _ = resolve_identity(alias_list, int(source_id))
        canonical = active_by_id.get(canonical_id)
        canonical_name = _record_value(canonical, "name") if canonical else None
        if not canonical_name:
            canonical_name = _record_value(alias, "target_name", "canonical_name")

        return {
            "item_id": canonical_id,
            "canonical_item_id": canonical_id,
            "canonical_name": canonical_name,
            "matched_name": _record_value(alias, "source_name", "alias_name", "name"),
            "match_type": "historical_alias",
            "alias_source_item_id": int(source_id),
        }

    return None


def parse_trend_period(value: Any, bucket: str = "month") -> str:
    """Parse a timestamp into a day/month trend bucket in UTC."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if abs(seconds) > 10_000_000_000:
            seconds /= 1000.0
        moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
    elif isinstance(value, str):
        text = value.strip()
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            # Some legacy SQLite timestamps use space separators and no offset.
            moment = datetime.fromisoformat(text[:19])
    else:
        raise ItemIdentityError(f"Unsupported trend timestamp: {value!r}")

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    if bucket == "day":
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%d")
    if bucket == "month":
        return moment.astimezone(timezone.utc).strftime("%Y-%m")
    raise ItemIdentityError(f"Unsupported trend bucket: {bucket!r}")


def aggregate_purchase_trend(
    records: Iterable[Mapping[str, Any]],
    edges: Iterable[Any] = (),
    bucket: str = "month",
    amount_field: str = "amount",
) -> dict[str, Any]:
    """Aggregate purchase/expense records after resolving alias identities."""
    edge_list = list(edges)
    buckets: dict[str, dict[str, Any]] = {}
    total_count = 0
    total_amount = 0.0

    for record in records:
        raw_item_id = _record_value(record, "item_id", "product_id")
        if raw_item_id is None:
            continue

        canonical_id, _ = resolve_identity(edge_list, int(raw_item_id))
        timestamp = _record_value(record, "created_at", "date", "timestamp")
        period = parse_trend_period(timestamp, bucket=bucket)
        amount = float(_record_value(record, amount_field, default=0.0) or 0.0)

        bucket_data = buckets.setdefault(
            period,
            {
                "period": period,
                "purchase_count": 0,
                "total_amount": 0.0,
                "items": {},
            },
        )
        item_bucket = bucket_data["items"].setdefault(
            str(canonical_id),
            {
                "item_id": canonical_id,
                "purchase_count": 0,
                "total_amount": 0.0,
            },
        )

        bucket_data["purchase_count"] += 1
        bucket_data["total_amount"] = round(bucket_data["total_amount"] + amount, 2)
        item_bucket["purchase_count"] += 1
        item_bucket["total_amount"] = round(item_bucket["total_amount"] + amount, 2)
        total_count += 1
        total_amount = round(total_amount + amount, 2)

    ordered_buckets = [buckets[key] for key in sorted(buckets)]
    for bucket_data in ordered_buckets:
        bucket_data["items"] = sorted(
            bucket_data["items"].values(), key=lambda item: int(item["item_id"])
        )

    return {
        "bucket": bucket,
        "total_purchase_count": total_count,
        "total_amount": total_amount,
        "buckets": ordered_buckets,
    }
