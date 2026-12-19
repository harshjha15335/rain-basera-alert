"""ShelterStatusTable helpers shared by the webhook and TranscribeDoneFn."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from boto3.dynamodb.conditions import Attr, Key

from .models import ContractError, ReportSource, Shelter, iso_ist

__all__ = ["by_staff_chat", "get", "in_zone", "record_count", "set_pending"]


def get(table: Any, shelter_id: str) -> Shelter | None:
    item = table.get_item(Key={"shelter_id": shelter_id}).get("Item")
    return Shelter.from_dict(item) if item else None


def by_staff_chat(table: Any, chat_id: int) -> Shelter | None:
    """The shelter whose staff_chat_id is ``chat_id``. A Scan: the demo has 6 shelters."""
    kwargs: dict[str, Any] = {"FilterExpression": Attr("staff_chat_id").eq(chat_id)}
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            return Shelter.from_dict(item)
        if "LastEvaluatedKey" not in page:
            return None
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def in_zone(table: Any, zone_id: str) -> tuple[list[Shelter], list[str]]:
    """(valid shelters, ids of malformed items) for one zone, via the ByZone GSI."""
    shelters, bad = [], []
    kwargs: dict[str, Any] = {"IndexName": "ByZone", "KeyConditionExpression": Key("zone_id").eq(zone_id)}
    while True:
        page = table.query(**kwargs)
        for item in page.get("Items", []):
            try:
                shelters.append(Shelter.from_dict(item))
            except ContractError:
                bad.append(str(item.get("shelter_id")))
        if "LastEvaluatedKey" not in page:
            return shelters, bad
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def set_pending(table: Any, shelter_id: str, count: int | None, transcript: str) -> None:
    """Remember what the parser heard. Nothing counts until staff confirm it."""
    names = {"#t": "last_transcript"}
    if count is None:
        table.update_item(
            Key={"shelter_id": shelter_id},
            UpdateExpression="SET #t = :t REMOVE pending_count",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues={":t": transcript[:500]},
        )
    else:
        table.update_item(
            Key={"shelter_id": shelter_id},
            UpdateExpression="SET #t = :t, pending_count = :c",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues={":t": transcript[:500], ":c": count},
        )


def record_count(table: Any, shelter_id: str, count: int, source: ReportSource, now: datetime) -> None:
    """Store a confirmed count. The condition keeps it within capacity and to the existing shelter."""
    table.update_item(
        Key={"shelter_id": shelter_id},
        UpdateExpression="SET free_beds = :c, reported_at = :r, report_source = :src REMOVE pending_count",
        ConditionExpression="attribute_exists(shelter_id) AND #cap >= :c",
        ExpressionAttributeNames={"#cap": "capacity"},  # CAPACITY is a DynamoDB reserved word
        ExpressionAttributeValues={":c": count, ":r": iso_ist(now), ":src": source.value},
    )
